# install-ckr6-runtime — pinning and regeneration

`action.yml` installs the CKR6 runtime in two phases (H2 / decision J8):

1. `actions/setup-python` (SHA-pinned) with an **exact** Python patch
   version (`3.11.18` at time of writing).
2. `pip install --require-hashes -r requirements-hashed.txt` — every
   third-party distribution in the closure of the six editable packages
   (plus `setuptools`/`wheel`, the build backends), exact-pinned, with
   the SHA-256 hash of **every** file PyPI lists for that version.
3. `pip install --no-deps --no-build-isolation -e <six locals>` in the
   original order. Editable locals cannot carry hashes; `--no-deps`
   guarantees this phase fetches nothing and `--no-build-isolation`
   guarantees the build backend is the pinned setuptools from phase 2.

Updates are deliberate PRs (Muse may prepare them for approval): a
Python patch bump, a dependency bump, or a change to any of the six
packages' declared dependencies all regenerate `requirements-hashed.txt`
in the same change. Never hand-edit a hash.

## Regenerating requirements-hashed.txt

Target is CPython 3.11 on `ubuntu-latest` x86_64. Direct inputs come
from the six packages' `pyproject.toml` files (re-check them; do not
trust this list blindly):

- `08_Tooling/reusable-capability-registry`: `PyYAML>=6.0,<7`
- `08_Tooling/agent-memory-context-manager`: (none)
- `08_Tooling/workflow-scheduler`: `PyYAML>=6.0,<7`, `PyGithub>=2.9.1,<3`,
  `requests>=2.31,<3`, `typer>=0.27,<1`, `rich>=15.0,<16`
- `src` (`instructional-workflow-contracts`): (none)
- `.` (`agent-os-navigation-registry`): (none)
- `08_Tooling/agent-os-execution-service`: local packages (above) plus
  `mcp>=2.3,<2.4`, `cryptography>=43,<52`
- Build backends: `setuptools>=74.1.0` (the strictest of the six
  `[build-system] requires`), `wheel`

Procedure (run secret-free; no provider/Notion/GitHub token needed):

```sh
# 1. Resolve the closure for the target interpreter/platform. Any host
#    Python works; the flags make pip resolve for cp311 linux x86_64.
python3 -m pip download --dest /tmp/ckr6-wheels \
  --python-version 3.11 --implementation cp --abi cp311 \
  --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 \
  --platform manylinux2014_x86_64 --platform linux_x86_64 \
  --only-binary=:all: --no-cache-dir \
  'PyYAML>=6.0,<7' 'PyGithub>=2.9.1,<3' 'requests>=2.31,<3' \
  'typer>=0.27,<1' 'rich>=15.0,<16' 'mcp>=2.3,<2.4' \
  'cryptography>=43,<52' 'setuptools>=74.1.0' 'wheel'

# 2. For each downloaded wheel (name==version), fetch
#    https://pypi.org/pypi/<name>/<version>/json and emit
#    `name==version` followed by `--hash=sha256:<digest>` for every
#    entry in `urls[].digests.sha256`. Verify the downloaded wheel's
#    own SHA-256 is in that set before writing the line.

# 3. Prove the result resolves under hash enforcement for the target:
python3 -m pip download --dest /tmp/ckr6-verify \
  --python-version 3.11 --implementation cp --abi cp311 \
  --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 \
  --platform manylinux2014_x86_64 --platform linux_x86_64 \
  --only-binary=:all: --no-cache-dir --require-hashes \
  -r .github/actions/install-ckr6-runtime/requirements-hashed.txt
```

Step 3 must download exactly the same distribution set as step 1.
Environment markers are evaluated for linux/cp311, so Windows-only or
pre-3.11-only transitive deps are correctly absent; this file is only
valid for the CI target above.

Residual: `pip` itself comes from the setup-python bundle and is not
hash-pinned here; the Python patch pin bounds it.
