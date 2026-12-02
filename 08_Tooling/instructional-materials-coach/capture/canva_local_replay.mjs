import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { basename, isAbsolute, resolve } from 'node:path';
import { captureCanvaLocally } from './replay_capture.mjs';

async function main([recording, profile, executable, outputParent, ...extra]) {
  if (extra.length || ![recording, profile, executable, outputParent].every((path) => path && isAbsolute(path))) {
    console.error('Usage: node canva_local_replay.mjs RECORDING DEDICATED_PROFILE BROWSER_EXECUTABLE PRIVATE_OUTPUT_PARENT (absolute paths)');
    return 2;
  }
  const rawRecording = await readFile(recording);
  const output = await mkdtemp(resolve(outputParent, 'canva-replay-'));
  const result = await captureCanvaLocally({
    rawRecording,
    captureId: basename(output),
    capturedAt: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
    screenshotDir: resolve(output, 'screenshots'),
    userDataDir: profile,
    launchOptions: { executablePath: executable },
  });
  if (result.capture) {
    await writeFile(resolve(output, 'capture.json'), JSON.stringify(result.capture, null, 2) + '\n', { mode: 0o600, flag: 'wx' });
  } else {
    const receipt = {
      status: result.status,
      failure: result.failure ?? { reason_code: 'artifact-recording-invalid' },
      partial_evidence: result.partial_evidence ?? null,
    };
    await writeFile(resolve(output, 'failure.json'), JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600, flag: 'wx' });
  }
  console.log(JSON.stringify({ status: result.status, failure: result.failure ?? null, output }));
  return result.status === 'valid' ? 0 : 1;
}

try { process.exitCode = await main(process.argv.slice(2)); }
catch { console.error('Local Canva capture could not read input or write its private output.'); process.exitCode = 2; }
