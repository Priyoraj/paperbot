// PaperBot's live demo: runs PaperBot's own Python code (demo/paperbot_demo.py) in this Web
// Worker with Pyodide, so the page stays responsive while it works.
// The page sends {id, method, args}; the worker answers {id, ok, state} or {id, ok, error},
// and while PaperBot works it streams its activity as {type: "event", event}.
import { loadPyodide } from "./pyodide/pyodide.mjs";

const HOME = "/home/pyodide";
const METHODS = ["reset", "state", "send_request", "check", "approve", "block",
                 "reply_to_prompt", "downloaded", "give_up"];
const progress = (text) => postMessage({ type: "progress", text });

const BOOT = `
import json, shutil, sys
sys.path.insert(0, "${HOME}/app")
import pyodide_http
pyodide_http.patch_all()    # requests goes through the browser
from paperbot_demo import Demo, browser_session

demo = None

def reset():
    global demo
    shutil.rmtree("${HOME}/demo", ignore_errors=True)
    demo = Demo("${HOME}/demo", http=browser_session(),
                on_event=lambda e: post_event(json.dumps(e)))
    return demo.state()

def call(method, args_json):
    try:
        if method == "reset" or demo is None:
            state = reset()
            if method == "reset":
                return json.dumps({"ok": True, "state": state})
        return json.dumps({"ok": True, "state": getattr(demo, method)(*json.loads(args_json))})
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return json.dumps({"ok": False, "error": str(exc) or exc.__class__.__name__})
`;

async function start() {
  progress("Starting Python in your browser…");
  const py = await loadPyodide({ indexURL: new URL("./pyodide/", import.meta.url).href });
  progress("Installing PaperBot…");
  const names = await (await fetch("wheels/index.json")).json();
  for (const name of names) {
    py.unpackArchive(await (await fetch("wheels/" + name)).arrayBuffer(), "wheel");
  }
  py.unpackArchive(await (await fetch("app.zip")).arrayBuffer(), "zip",
                   { extractDir: HOME + "/app" });
  py.globals.set("post_event", (json) => postMessage({ type: "event", event: JSON.parse(json) }));
  py.runPython(BOOT);
  const call = py.globals.get("call");
  JSON.parse(call("reset", "[]"));
  return call;
}

const ready = start();
ready.then(() => postMessage({ type: "ready" }),
           (e) => postMessage({ type: "fatal", text: String((e && e.message) || e) }));

onmessage = async (e) => {
  const { id, method, args } = e.data;
  let call;
  try {
    call = await ready;
  } catch (err) {
    postMessage({ id, ok: false, error: "Python could not start in this browser." });
    return;
  }
  if (!METHODS.includes(method)) {
    postMessage({ id, ok: false, error: "unknown action " + method });
    return;
  }
  postMessage({ id, ...JSON.parse(call(method, JSON.stringify(args || []))) });
};
