let worker, running = false, next = 0;
const requests = new Map();

function fail() {
  worker?.terminate();
  worker = undefined;
  running = false;
  for (const {reject} of requests.values()) reject(new Error("Engine unavailable"));
  requests.clear();
}

export function execute(payload, generation) {
  if (!worker) {
    worker = new Worker(new URL("./engine-worker.js", import.meta.url));
    worker.onerror = fail;
    worker.onmessageerror = fail;
    worker.onmessage = ({data}) => {
      const task = requests.get(data.id);
      if (data.failure) { fail(); return; }
      if (!task) return;
      running = true;
      requests.delete(data.id);
      task.resolve(new Response(JSON.stringify(data.body), {status:data.status}));
    };
  }
  return new Promise((resolve, reject) => {
    const id = ++next;
    const timer = setTimeout(fail, running ? 30000 : 240000);
    requests.set(id, {
      resolve: val => { clearTimeout(timer); resolve(val); },
      reject: err => { clearTimeout(timer); reject(err); }
    });
    worker.postMessage({id,payload,generation});
  });
}
