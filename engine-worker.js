// Each open page owns a Python interpreter and a temporary SQLite database.
// Only structured action data crosses the boundary. No user code is evaluated.
importScripts("./runtime/pyodide.js");
const base = new URL(".", self.location.href);
async function start() {
  const [py, files] = await Promise.all([
    loadPyodide({indexURL: new URL("runtime/", base).href, packages: ["sqlite3"]}),
    Promise.all(["engine.py", "fixtures.json", "schema.sql", "browser_session.py"].map(async name => {
      const res = await fetch(new URL(name, base));
      if (!res.ok) throw Error("Missing engine resource");
      return [name, await res.text()];
    }))
  ]);
  files.forEach(([name, text]) => py.FS.writeFile(name, text));
  return py.runPython("from browser_session import exchange\nexchange");
}
const ready = start();
ready.catch(() => {});
self.onmessage = async ({data}) => {
  try {
    const exchange = await ready;
    const [status, body] = JSON.parse(exchange(JSON.stringify(data)));
    postMessage({id:data.id, status, body});
  } catch {
    postMessage({id:data.id, failure:true});
  }
};
