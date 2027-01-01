// Runs the project's own Python in the browser, beside the page, so that the
// page never stops moving. It is started from a blob, because only then does
// the page's rule hold for it as well: talk to no other computer.
// There is no import at the top of this file: Firefox takes what a module brings
// along for another worker, which that rule forbids, and then nothing starts.

const at = new URL('../python/', import.meta.url).href;

// What Python loads by itself. If one of these fails it says nothing and waits
// for ever, so they are fetched here first, and come from the cache then.
const PARTS = ['pyodide.asm.mjs', 'pyodide.asm.wasm', 'python_stdlib.zip',
  'pyodide-lock.json'];
const SIZE = 13512778;
let got = 0, told = -1;

async function part(name) {
  const answer = await fetch(at + name);
  if (!answer.ok) throw new Error(`${name} did not come: ${answer.status}`);
  const pieces = [], reader = answer.body.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    pieces.push(value);
    if (name === 'atlas.zip') continue;
    got += value.length;
    const share = Math.min(99, Math.floor(100 * got / SIZE));
    if (share > told) postMessage({ share: told = share });
  }
  return new Blob(pieces).arrayBuffer();
}

const late = (seconds) => new Promise((_, fail) => setTimeout(() => fail(
  new Error('Python did not start')), seconds * 1000));

const ready = (async () => {
  const [code] = await Promise.all(['atlas.zip', ...PARTS].map(part));
  const { loadPyodide } = await import(`${at}pyodide.mjs`);
  const python = await Promise.race([loadPyodide({ indexURL: at }), late(90)]);
  python.unpackArchive(code, 'zip');
  return python.pyimport('atlas.systems.in_browser').answer;
})();

ready.then(() => postMessage({ ready: true }),
  (fault) => postMessage({ failed: String(fault) }));

onmessage = async ({ data }) => {
  try {
    const answer = await ready;
    const bytes = data.file ? new Uint8Array(data.file) : undefined;
    postMessage({ id: data.id,
      said: JSON.parse(answer(data.what, JSON.stringify(data.asked), bytes)) });
  } catch (fault) {
    postMessage({ id: data.id, failed: String(fault) });
  }
};
