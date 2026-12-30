"""Append-only, content-addressed local checkpoint store.

The intended production root is ``$(git rev-parse --git-common-dir)/agent-os-checkpoints/``
(see ``README.md``), but resolving that path requires a ``git`` subprocess
call, which this package deliberately never performs -- the caller resolves
``store_root`` and passes it in. This module then owns everything below
that path: atomic content-addressed writes, tamper detection, quarantine,
and bounded retention/size enforcement. Nothing here is ever committed to
the Git-tracked working tree.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .identity import (
    CHECKPOINT_ID_DOMAIN,
    canonical_content_id,
    canonical_json_bytes,
    domain_digest,
)
from .models import (
    CANONICAL_STAGE_ORDER,
    MAX_SERIALIZED_BYTES,
    ExecutionCheckpoint,
    InvalidationState,
    checkpoint_from_dict,
    deserialize_checkpoint,
    serialize_checkpoint,
)

MAX_RECORDS_PER_ISSUE = 512
MAX_BYTES_PER_ISSUE = 32 * 1024 * 1024
QUARANTINE_DOMAIN = "agent-os.execution-checkpoint.quarantine"
_STAGE_INDEX = {stage: index for index, stage in enumerate(CANONICAL_STAGE_ORDER)}


class CheckpointStoreUnavailable(RuntimeError):
    """Raised when the store root cannot be used for reads or writes.

    Per the design contract: an unavailable store means read-only stages
    become ``rerun-required`` and mutating stages become ``manual-review``
    -- never that a mutation is assumed not to have occurred.
    """


class CheckpointStoreCapacityExceeded(RuntimeError):
    """Raised when a new write would exceed the per-issue size or count cap.

    New writes are refused; existing records are never auto-pruned.
    """


class CheckpointStoreIntegrityConflict(RuntimeError):
    """Checkpoint publication conflicts with immutable bytes or accepted lineage."""


class CheckpointNotFound(LookupError):
    """Raised when no valid checkpoint with the requested exact id exists."""


class CheckpointQuarantined(LookupError):
    """Raised when the requested checkpoint_id is known but quarantined."""


@dataclass(frozen=True, slots=True)
class AppendOutcome:
    checkpoint_id: str
    path: Path
    already_present: bool


@dataclass(frozen=True, slots=True)
class LoadedCheckpoint:
    checkpoint: ExecutionCheckpoint
    path: Path


@dataclass(frozen=True, slots=True)
class QuarantinedEntry:
    checkpoint_id: str | None
    path: Path
    reason: str


@dataclass(frozen=True, slots=True)
class LoadResult:
    """Result of loading and verifying every record for one issue.

    Never raises for a single bad file: a record that fails id
    recomputation, fails schema validation, or was already quarantined is
    reported in ``quarantined`` rather than raised, so the environment stays
    inspectable after a partial failure.
    """

    valid: tuple[LoadedCheckpoint, ...]
    quarantined: tuple[QuarantinedEntry, ...]
    quarantined_checkpoint_ids: frozenset[str]


def _issue_dirname(issue_number: int) -> str:
    if type(issue_number) is not int or issue_number < 1:
        raise TypeError("issue_number must be a positive built-in integer")
    return f"issue-{issue_number}"


def issue_store_dir(store_root: Path, issue_number: int) -> Path:
    return Path(store_root) / _issue_dirname(issue_number)


def _checkpoints_dir(issue_dir: Path) -> Path:
    return issue_dir / "checkpoints"


def _quarantine_dir(issue_dir: Path) -> Path:
    return issue_dir / "quarantine"


def _head_path(issue_dir: Path) -> Path:
    return issue_dir / "HEAD"


def _filename_for_checkpoint_id(checkpoint_id: str) -> str:
    # checkpoint_id is "<domain>:<64-hex>"; the filename uses the hex suffix
    # only, since ":" is unsafe in filenames on some filesystems.
    return f"{checkpoint_id.rsplit(':', 1)[-1]}.json"


def _reject_symlink(path: Path) -> None:
    try:
        mode = os.lstat(os.fspath(path)).st_mode
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CheckpointStoreUnavailable(f"unable to stat {path}") from exc
    import stat as _stat

    if _stat.S_ISLNK(mode):
        raise CheckpointStoreUnavailable(f"refusing a symlinked store path: {path}")


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _open_directory_impl(directory: Path, *, create: bool = False):
    """Generator implementation used by the fixed contextmanager adapter.

    Keeping the security-critical directory traversal undecorated makes it
    directly mutation-testable; the public context manager remains identical.
    """
    """Walk pinned descriptors; never look through a symlink component."""
    path = directory.absolute()
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(path.anchor, flags)
    except (OSError, AttributeError) as exc:
        raise CheckpointStoreUnavailable("secure directory open unavailable") from exc
    try:
        for name in path.parts[1:]:
            if name == "..":
                raise CheckpointStoreUnavailable("refusing parent traversal in store path")
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(name, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise CheckpointStoreUnavailable(f"unable to use store directory {directory}") from exc
    finally:
        os.close(fd)


# A single standard-library adapter preserves yield/finally and descriptor
# lifetime semantics without hiding the traversing implementation from mutmut.
_open_directory = contextmanager(_open_directory_impl)


def _read_at(fd: int, filename: str, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(filename, flags, dir_fd=fd), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise CheckpointStoreUnavailable("refusing non-regular store record")
        return handle.read(max_bytes + 1)


def _read_immutable_record(directory: Path, filename: str, max_bytes: int) -> bytes:
    with _open_directory(directory) as fd:
        return _read_at(fd, filename, max_bytes)


def _atomic_write(
    directory: Path, filename: str, payload: bytes
) -> tuple[Path, bool]:
    """Publish content atomically without ever overwriting an existing record.

    ``tempfile.mkstemp`` creates the temporary file with exclusive ``O_EXCL``
    semantics. ``os.link`` then publishes that completed file atomically and
    fails if the content-addressed destination already exists.

    Returns ``(path, already_present)``. Identical existing bytes are an
    idempotent success; different existing bytes are an integrity conflict.
    """

    final_path = directory / filename
    _reject_symlink(final_path)

    descriptor = None
    temp_name = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            dir=os.fspath(directory), prefix=".tmp-", suffix=".json"
        )
        handle = os.fdopen(descriptor, "wb")
        descriptor = None
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

        already_present = False
        try:
            os.link(temp_name, os.fspath(final_path))
        except FileExistsError:
            _reject_symlink(final_path)
            try:
                existing = final_path.read_bytes()
            except OSError as exc:
                raise CheckpointStoreUnavailable(
                    f"unable to verify existing content at {final_path}"
                ) from exc
            if existing != payload:
                raise CheckpointStoreIntegrityConflict(
                    f"content-addressed path already holds different content: {final_path}"
                ) from None
            already_present = True
        except OSError as exc:
            raise CheckpointStoreUnavailable(
                f"unable to publish {final_path}"
            ) from exc

        try:
            _sync_directory(directory)
        except OSError as exc:
            raise CheckpointStoreUnavailable(
                f"unable to confirm durable publication of {final_path}"
            ) from exc
        return final_path, already_present
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temp_name is not None:
            try:
                os.remove(temp_name)
            except FileNotFoundError:
                pass


def _ensure_dir(path: Path) -> None:
    """Create missing components and make their directory entries durable."""
    _reject_symlink(path)
    parent = path.parent
    if parent != path and not parent.is_dir():
        _ensure_dir(parent)
    try:
        path.mkdir(exist_ok=True)
        _reject_symlink(path)
        if parent != path:
            # Also sync an existing entry: a concurrent creator or an earlier
            # interrupted publication may not have durably recorded it yet.
            _sync_directory(parent)
    except OSError as exc:
        raise CheckpointStoreUnavailable(f"unable to prepare durable directory {path}") from exc


@contextmanager
def _issue_write_lock(issue_dir: Path) -> Iterator[None]:
    """Serialize admission and publication on the existing issue directory inode."""
    try:
        import fcntl
    except ImportError as exc:
        raise CheckpointStoreUnavailable("checkpoint store locking is unavailable") from exc
    _ensure_dir(issue_dir)
    descriptor = None
    try:
        descriptor = os.open(
            issue_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
        raise CheckpointStoreUnavailable(f"unable to lock {issue_dir}") from exc
    try:
        yield
    finally:
        os.close(descriptor)


def _is_published_json(path: Path) -> bool:
    return path.suffix == ".json" and not path.name.startswith(".tmp-") and path.is_file()


def _parent_failure(
    checkpoint: ExecutionCheckpoint,
    parent: ExecutionCheckpoint | None,
    quarantined_ids: set[str] | frozenset[str],
) -> str | None:
    if checkpoint.parent_checkpoint_id in quarantined_ids:
        return "descendant of a quarantined checkpoint"
    if parent is None:
        return "missing parent checkpoint"
    if parent.issue_number != checkpoint.issue_number:
        return "parent belongs to a different issue_number"
    if parent.execution_id != checkpoint.execution_id:
        return "parent belongs to a different execution_id"
    if (
        _STAGE_INDEX[checkpoint.checkpoint_stage] < _STAGE_INDEX[parent.checkpoint_stage]
        and checkpoint.invalidation_state is not InvalidationState.INVALIDATED
    ):
        return "checkpoint stage order moves backward without invalidation"
    return None


def _existing_records_footprint(checkpoints_dir: Path) -> tuple[int, int]:
    if not checkpoints_dir.exists():
        return 0, 0
    count = 0
    total_bytes = 0
    for entry in checkpoints_dir.iterdir():
        if _is_published_json(entry):
            count += 1
            total_bytes += entry.stat().st_size
    return count, total_bytes



def _append_bounded_record(
    directory: Path,
    filename: str,
    payload: bytes,
    *,
    max_record_bytes: int,
    max_records: int,
    max_store_bytes: int,
    oversized_message: str,
    capacity_message: str,
) -> tuple[Path, bool]:
    """Append an immutable record with serialized capacity admission.

    Reuses the checkpoint store's directory-inode lock and atomic writer,
    avoiding the count-then-write race across distinct content identities.
    Callers retain their wire identity, namespace, and error vocabulary.
    """
    # Preserve the old per-record admission order: oversized payloads never
    # create a directory. A lock is still required for the capacity decision.
    if len(payload) > max_record_bytes:
        raise CheckpointStoreCapacityExceeded(oversized_message)
    with _issue_write_lock(directory):
        destination = directory / filename
        _reject_symlink(destination)
        if not destination.exists():
            count, total_bytes = _existing_records_footprint(directory)
            if count + 1 > max_records or total_bytes + len(payload) > max_store_bytes:
                raise CheckpointStoreCapacityExceeded(capacity_message)
        return _atomic_write(directory, filename, payload)


def _read_persisted_record_bytes(
    directory: Path,
    filename: str,
    record_id: str,
    *,
    not_found_type: type[LookupError],
) -> bytes:
    """Read an immutable record with existing path-safety and missing semantics.

    The caller owns canonical identity validation, deserialization, size
    limits and any store-specific integrity exception.
    """
    path = directory / filename
    try:
        return _read_immutable_record(directory, filename, MAX_SERIALIZED_BYTES)
    except FileNotFoundError as exc:
        raise not_found_type(record_id) from exc
    except (OSError, CheckpointStoreUnavailable) as exc:
        raise CheckpointStoreUnavailable(f"unable to read {path}") from exc


def _load_bounded_json_record(
    directory: Path,
    filename: str,
    record_id: str,
    *,
    not_found_type: type[LookupError],
    max_record_bytes: int,
    oversized_message: str,
    malformed_message: str,
) -> object:
    """Read bounded JSON without changing store-specific reconstruction rules."""
    payload = _read_persisted_record_bytes(
        directory, filename, record_id, not_found_type=not_found_type
    )
    if len(payload) > max_record_bytes:
        raise CheckpointStoreIntegrityConflict(oversized_message)
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CheckpointStoreIntegrityConflict(malformed_message) from exc


def append_checkpoint(store_root: Path | str, checkpoint: ExecutionCheckpoint) -> AppendOutcome:
    """Append one immutable checkpoint record, atomically and idempotently.

    Refuses (raises ``CheckpointStoreCapacityExceeded``) rather than
    auto-pruning when the per-issue record count or byte budget would be
    exceeded by a genuinely new record. An idempotent duplicate of a
    non-quarantined record is accepted regardless of the current footprint,
    since it performs no new write.
    """

    if type(checkpoint) is not ExecutionCheckpoint:
        raise TypeError("checkpoint must be an exact ExecutionCheckpoint")

    issue_dir = issue_store_dir(Path(store_root), checkpoint.issue_number)
    with _issue_write_lock(issue_dir):
        return _append_locked(Path(store_root), issue_dir, checkpoint)


def _append_locked(store_root: Path, issue_dir: Path, checkpoint: ExecutionCheckpoint) -> AppendOutcome:
    # Revocation applies even to genesis checkpoints and identical replays.
    # A successful append must not resurrect quarantined evidence.
    loaded = load_checkpoints(store_root, checkpoint.issue_number)
    if checkpoint.checkpoint_id in loaded.quarantined_checkpoint_ids:
        raise CheckpointStoreIntegrityConflict("checkpoint is quarantined")
    if checkpoint.parent_checkpoint_id is not None:
        parent = next(
            (item.checkpoint for item in loaded.valid
             if item.checkpoint.checkpoint_id == checkpoint.parent_checkpoint_id),
            None,
        )
        reason = _parent_failure(checkpoint, parent, loaded.quarantined_checkpoint_ids)
        if reason is not None:
            raise CheckpointStoreIntegrityConflict(reason)
    for item in loaded.valid:
        prior = item.checkpoint
        if prior.checkpoint_id == checkpoint.checkpoint_id or prior.execution_id != checkpoint.execution_id:
            continue
        if prior.parent_checkpoint_id == checkpoint.parent_checkpoint_id:
            reason = (
                "execution chain must contain exactly one genesis checkpoint"
                if checkpoint.parent_checkpoint_id is None else "forked execution chain"
            )
            raise CheckpointStoreIntegrityConflict(reason)

    checkpoints_dir = _checkpoints_dir(issue_dir)
    _ensure_dir(checkpoints_dir)

    filename = _filename_for_checkpoint_id(checkpoint.checkpoint_id)
    payload = serialize_checkpoint(checkpoint)
    if len(payload) > MAX_SERIALIZED_BYTES:
        raise CheckpointStoreCapacityExceeded("checkpoint exceeds the per-record size bound")

    destination_existed_before_write = (checkpoints_dir / filename).exists()
    if not destination_existed_before_write:
        count, total_bytes = _existing_records_footprint(checkpoints_dir)
        if count + 1 > MAX_RECORDS_PER_ISSUE or total_bytes + len(payload) > MAX_BYTES_PER_ISSUE:
            raise CheckpointStoreCapacityExceeded(
                f"issue {checkpoint.issue_number} checkpoint store is at capacity"
            )

    path, already_present = _atomic_write(checkpoints_dir, filename, payload)

    try:
        _write_head(issue_dir, checkpoint.checkpoint_id)
    except CheckpointStoreUnavailable:
        # HEAD is a reconstructable fast-path hint only; a failure to update
        # it never invalidates the append itself.
        pass

    return AppendOutcome(
        checkpoint_id=checkpoint.checkpoint_id, path=path, already_present=already_present
    )


def _write_head(issue_dir: Path, checkpoint_id: str) -> None:
    """Best-effort atomic update of the reconstructable mutable HEAD hint."""

    payload = (checkpoint_id + "\n").encode("utf-8")
    head_path = _head_path(issue_dir)
    _reject_symlink(head_path)

    descriptor = None
    temp_name = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            dir=os.fspath(issue_dir), prefix=".tmp-head-"
        )
        handle = os.fdopen(descriptor, "wb")
        descriptor = None
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, os.fspath(head_path))
        temp_name = None
        _sync_directory(issue_dir)
    except OSError as exc:
        raise CheckpointStoreUnavailable(
            f"unable to write {head_path}"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temp_name is not None:
            try:
                os.remove(temp_name)
            except FileNotFoundError:
                pass


def read_head(store_root: Path | str, issue_number: int) -> str | None:
    """Best-effort HEAD read. Never authoritative -- see ``load_checkpoints``."""

    issue_dir = issue_store_dir(Path(store_root), issue_number)
    head_path = _head_path(issue_dir)
    try:
        text = head_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CheckpointStoreUnavailable(f"unable to read {head_path}") from exc
    return text or None


def write_quarantine_record(
    store_root: Path | str, issue_number: int, checkpoint_id: str | None, reason: str
) -> Path:
    """Record a quarantine decision as a new, separate, content-addressed fact.

    The quarantined checkpoint's own file is never deleted or modified --
    quarantine is additive evidence, not a mutation of history.
    """

    issue_dir = issue_store_dir(Path(store_root), issue_number)
    if checkpoint_id is not None:
        canonical_content_id(checkpoint_id, CHECKPOINT_ID_DOMAIN, "checkpoint_id")
        if not issue_dir.is_dir():
            raise CheckpointNotFound("quarantine target checkpoint does not exist")
    with _issue_write_lock(issue_dir):
        return _write_quarantine_locked(issue_dir, issue_number, checkpoint_id, reason)


def _write_quarantine_locked(
    issue_dir: Path, issue_number: int, checkpoint_id: str | None, reason: str,
) -> Path:
    if checkpoint_id is not None:
        target = _checkpoints_dir(issue_dir) / _filename_for_checkpoint_id(checkpoint_id)
        _reject_symlink(target)
        if not target.is_file():
            raise CheckpointNotFound("quarantine target checkpoint does not exist")
    quarantine_dir = _quarantine_dir(issue_dir)
    _ensure_dir(quarantine_dir)

    record = {
        "schema": QUARANTINE_DOMAIN,
        "schema_version": "1.0",
        "issue_number": issue_number,
        "checkpoint_id": checkpoint_id,
        "reason": reason[:256],
    }
    quarantine_id = domain_digest(QUARANTINE_DOMAIN, record)
    payload = canonical_json_bytes({**record, "quarantine_id": quarantine_id})
    filename = f"{quarantine_id.rsplit(':', 1)[-1]}.json"
    path, _already_present = _atomic_write(quarantine_dir, filename, payload)
    return path


def _checkpoint_id_from_filename(path: Path) -> str | None:
    """Recover the content-addressed id represented by a checkpoint filename."""

    if path.suffix != ".json":
        return None
    digest = path.stem
    try:
        return canonical_content_id(f"{CHECKPOINT_ID_DOMAIN}:{digest}", CHECKPOINT_ID_DOMAIN,
                                    "checkpoint_id")
    except ValueError:
        return None


def load_checkpoints(store_root: Path | str, issue_number: int) -> LoadResult:
    """Load and verify every checkpoint and its complete parent chain."""

    issue_dir = issue_store_dir(Path(store_root), issue_number)
    _reject_symlink(issue_dir)
    already_quarantined, quarantined = _load_quarantine(issue_dir, issue_number)
    checkpoints_dir = _checkpoints_dir(issue_dir)
    if not checkpoints_dir.exists():
        return LoadResult(valid=(), quarantined=tuple(quarantined),
                          quarantined_checkpoint_ids=frozenset(already_quarantined))
    quarantined_ids: set[str] = set(already_quarantined)
    valid: list[LoadedCheckpoint] = []

    for entry in sorted(checkpoints_dir.iterdir()):
        if not _is_published_json(entry):
            continue

        filename_id = _checkpoint_id_from_filename(entry)

        try:
            payload = _read_immutable_record(checkpoints_dir, entry.name, MAX_SERIALIZED_BYTES)
        except (OSError, CheckpointStoreUnavailable) as exc:
            if filename_id is not None:
                quarantined_ids.add(filename_id)
            quarantined.append(
                QuarantinedEntry(
                    checkpoint_id=filename_id,
                    path=entry,
                    reason=f"unreadable: {exc}",
                )
            )
            continue

        try:
            checkpoint = deserialize_checkpoint(payload)
        except (TypeError, ValueError) as exc:
            # The filename is content-addressed and preserves the original
            # identifier even when tampering makes the embedded record fail
            # validation. Descendants may therefore still be identified.
            if filename_id is not None:
                quarantined_ids.add(filename_id)
            quarantined.append(
                QuarantinedEntry(
                    checkpoint_id=filename_id,
                    path=entry,
                    reason=f"invalid: {exc}",
                )
            )
            continue

        expected_filename = _filename_for_checkpoint_id(checkpoint.checkpoint_id)
        if entry.name != expected_filename:
            quarantined_ids.add(checkpoint.checkpoint_id)
            if filename_id is not None:
                quarantined_ids.add(filename_id)
            quarantined.append(
                QuarantinedEntry(
                    checkpoint_id=checkpoint.checkpoint_id,
                    path=entry,
                    reason="filename does not match recomputed checkpoint_id",
                )
            )
            continue

        if checkpoint.issue_number != issue_number:
            quarantined_ids.add(checkpoint.checkpoint_id)
            quarantined.append(
                QuarantinedEntry(checkpoint.checkpoint_id, entry,
                                 "checkpoint issue_number does not match store issue_number")
            )
            continue

        if checkpoint.checkpoint_id in already_quarantined:
            quarantined_ids.add(checkpoint.checkpoint_id)
            quarantined.append(
                QuarantinedEntry(
                    checkpoint_id=checkpoint.checkpoint_id,
                    path=entry,
                    reason="previously quarantined",
                )
            )
            continue

        valid.append(LoadedCheckpoint(checkpoint=checkpoint, path=entry))

    remaining = list(valid)

    while True:
        to_quarantine: dict[str, str] = {}
        by_id = {
            item.checkpoint.checkpoint_id: item
            for item in remaining
        }

        # Validate every direct parent relationship.
        for item in remaining:
            checkpoint = item.checkpoint
            parent_id = checkpoint.parent_checkpoint_id
            if parent_id is None:
                continue

            parent = by_id.get(parent_id)
            reason = _parent_failure(
                checkpoint, parent.checkpoint if parent is not None else None, quarantined_ids,
            )
            if reason is not None:
                to_quarantine[checkpoint.checkpoint_id] = reason

        # Remove direct failures before checking whole-chain shape.
        if not to_quarantine:
            by_execution: dict[str, list[LoadedCheckpoint]] = {}
            for item in remaining:
                by_execution.setdefault(
                    item.checkpoint.execution_id, []
                ).append(item)

            for execution_items in by_execution.values():
                roots = [
                    item
                    for item in execution_items
                    if item.checkpoint.parent_checkpoint_id is None
                ]

                if len(roots) != 1:
                    for item in execution_items:
                        to_quarantine[item.checkpoint.checkpoint_id] = (
                            "execution chain must contain exactly one genesis checkpoint"
                        )
                    continue

                children: dict[str, list[LoadedCheckpoint]] = {}
                for item in execution_items:
                    parent_id = item.checkpoint.parent_checkpoint_id
                    if parent_id is not None:
                        children.setdefault(parent_id, []).append(item)

                fork_found = False
                for siblings in children.values():
                    if len(siblings) > 1:
                        fork_found = True
                        for child in siblings:
                            to_quarantine[child.checkpoint.checkpoint_id] = (
                                "forked execution chain"
                            )

                if fork_found:
                    continue

                # Prove every accepted record is reachable from the one
                # genesis record through one linear predecessor chain.
                visited: set[str] = set()
                current: LoadedCheckpoint | None = roots[0]
                while current is not None:
                    current_id = current.checkpoint.checkpoint_id
                    if current_id in visited:
                        break
                    visited.add(current_id)
                    next_items = children.get(current_id, [])
                    current = next_items[0] if next_items else None

                for item in execution_items:
                    if item.checkpoint.checkpoint_id not in visited:
                        to_quarantine[item.checkpoint.checkpoint_id] = (
                            "execution chain is disconnected or cyclic"
                        )

        if not to_quarantine:
            break

        kept: list[LoadedCheckpoint] = []
        for item in remaining:
            checkpoint_id = item.checkpoint.checkpoint_id
            reason = to_quarantine.get(checkpoint_id)
            if reason is None:
                kept.append(item)
                continue

            quarantined_ids.add(checkpoint_id)
            quarantined.append(
                QuarantinedEntry(
                    checkpoint_id=checkpoint_id,
                    path=item.path,
                    reason=reason,
                )
            )
        remaining = kept

    # Return each execution in deterministic parent-chain order.
    final_by_id = {
        item.checkpoint.checkpoint_id: item
        for item in remaining
    }
    depth_cache: dict[str, int] = {}

    def chain_depth(item: LoadedCheckpoint) -> int:
        checkpoint_id = item.checkpoint.checkpoint_id
        if checkpoint_id in depth_cache:
            return depth_cache[checkpoint_id]

        parent_id = item.checkpoint.parent_checkpoint_id
        if parent_id is None:
            depth = 0
        else:
            depth = chain_depth(final_by_id[parent_id]) + 1

        depth_cache[checkpoint_id] = depth
        return depth

    remaining.sort(
        key=lambda item: (
            item.checkpoint.execution_id,
            chain_depth(item),
            item.checkpoint.checkpoint_id,
        )
    )

    return LoadResult(
        valid=tuple(remaining),
        quarantined=tuple(quarantined),
        quarantined_checkpoint_ids=frozenset(quarantined_ids),
    )


def _read_quarantine_target(entry: Path, issue_number: int) -> str | None:
    try:
        record = json.loads(_read_immutable_record(entry.parent, entry.name, MAX_SERIALIZED_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError, CheckpointStoreUnavailable):
        raise ValueError("unreadable") from None

    if type(record) is not dict or set(record) != {
        "schema", "schema_version", "issue_number", "checkpoint_id", "reason", "quarantine_id",
    }:
        raise ValueError("invalid structure")
    if (
        record["schema"] != QUARANTINE_DOMAIN
        or record["schema_version"] != "1.0"
        or type(record["issue_number"]) is not int
        or record["issue_number"] != issue_number
        or type(record["reason"]) is not str
        or len(record["reason"]) > 256
        or type(record["quarantine_id"]) is not str
    ):
        raise ValueError("invalid values")

    checkpoint_id = record["checkpoint_id"]
    if checkpoint_id is not None:
        try:
            canonical_content_id(checkpoint_id, CHECKPOINT_ID_DOMAIN, "checkpoint_id")
        except (TypeError, ValueError):
            raise ValueError("invalid checkpoint id") from None
    claimed_id = record.pop("quarantine_id")
    expected_id = domain_digest(QUARANTINE_DOMAIN, record)
    if claimed_id != expected_id or entry.name != _filename_for_checkpoint_id(expected_id):
        raise ValueError("identity mismatch")
    return checkpoint_id


def _load_quarantine(
    issue_dir: Path, issue_number: int,
) -> tuple[set[str], list[QuarantinedEntry]]:
    """Load verified revocations; corrupted revocation evidence blocks this issue.

    A malformed quarantine record has no trustworthy target identity. Ignoring
    it could silently restore eligibility to a previously quarantined
    checkpoint and its descendants. Other issue stores remain independent.
    """
    ids: set[str] = set()
    quarantine_dir = _quarantine_dir(issue_dir)
    if quarantine_dir.exists():
        for entry in sorted(quarantine_dir.iterdir()):
            if not _is_published_json(entry):
                continue
            try:
                checkpoint_id = _read_quarantine_target(entry, issue_number)
            except ValueError as exc:
                raise CheckpointStoreUnavailable(
                    f"malformed quarantine record {entry}: {exc}"
                ) from exc
            if checkpoint_id is not None:
                ids.add(checkpoint_id)
    return ids, []


def store_is_available(store_root: Path | str) -> bool:
    """Bounded, side-effect-free-on-failure check that the store root is usable."""

    root = Path(store_root)
    try:
        _reject_symlink(root)
        if root.exists() and not root.is_dir():
            return False
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".write-probe"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return False
    return True


def retention_cutoff_epoch_seconds(*, terminal: bool, now: float | None = None) -> float:
    """Retention boundary: 30 days after terminal state, 14 days otherwise."""

    reference = time.time() if now is None else now
    days = 30 if terminal else 14
    return reference - (days * 24 * 60 * 60)


def load_checkpoint_by_id(
    store_root: Path | str, issue_number: int, checkpoint_id: str
) -> ExecutionCheckpoint:
    """Bounded exact lookup of one #895 checkpoint by its descriptor-bound id.

    Reuses ``load_checkpoints`` unchanged -- full parent-chain verification,
    quarantine, and content-address reverification -- and selects the single
    matching record from its result. Fails closed rather than fabricating or
    guessing: a checkpoint that is missing, quarantined, or present more than
    once under one identity (structurally unreachable under the existing
    content-addressed atomic writes, guarded here only defensively) never
    returns a value.
    """

    if type(checkpoint_id) is not str or not checkpoint_id:
        raise TypeError("checkpoint_id must be a non-empty built-in str")

    result = load_checkpoints(store_root, issue_number)

    if checkpoint_id in result.quarantined_checkpoint_ids:
        raise CheckpointQuarantined(checkpoint_id)

    matches = [
        item.checkpoint
        for item in result.valid
        if item.checkpoint.checkpoint_id == checkpoint_id
    ]
    if not matches:
        raise CheckpointNotFound(checkpoint_id)
    if len(matches) > 1:
        raise CheckpointStoreIntegrityConflict(
            f"more than one valid record claims checkpoint_id {checkpoint_id}"
        )
    return matches[0]
