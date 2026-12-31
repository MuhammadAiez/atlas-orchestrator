// Runs the project's own Python in the browser, beside the page, so that the
// page never stops moving. It is started from a blob, because only then does
// the page's rule hold for it as well: talk to no other computer.
import { loadPyodide } from '../python/pyodide.mjs';

const at = new URL('../python/', import.meta.url).href;

const ready = (async () => {
  const [python, code] = await Promise.all([
    loadPyodide({ indexURL: at }),
    fetch(`${at}atlas.zip`).then((answer) => {
      if (!answer.ok) throw new Error('the program was not found');
      return answer.arrayBuffer();
    }),
  ]);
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
