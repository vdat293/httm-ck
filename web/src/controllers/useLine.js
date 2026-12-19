import { useEffect, useState } from "react";
import { api } from "./lineApi.js";

export function useLine() {
  const [data, setData] = useState();
  const [camera, setCamera] = useState(0);
  const [scanError, setScanError] = useState("");
  const [config, setConfig] = useState(null);
  const [revision, setRevision] = useState(0);
  const slot = data?.mode ? data.slot : camera;
  const cam = data?.cameras[slot];
  const check = !!(data?.online && !data.mode && cam?.active);

  useEffect(() => {
    let closed = false, timer;
    async function poll() {
      try {
        const next = await api("line/status");
        if (closed) return;
        setData(next);
        if (next.mode) setCamera(next.slot);
        const index = next.mode ? next.slot : camera;
        if (!document.hidden && next.cameras[index]?.active && (!next.observing || next.scan_slot !== index)) {
          try {
            await api("line/observe?slot=" + index, "POST");
            if (!closed) setScanError("");
          } catch (error) {
            if (!closed) setScanError(error.message);
          }
        } else setScanError("");
      } catch {
        if (!closed) setData(null);
      }
      if (!closed) timer = setTimeout(poll, document.hidden ? 1600 : 180);
    }
    poll();
    return () => { closed = true; clearTimeout(timer); };
  }, [camera, revision]);

  useEffect(() => {
    setConfig(null);
    if (!check) return;
    let closed = false, timer;
    async function readiness() {
      if (document.hidden) {
        timer = setTimeout(readiness, 1500);
        return;
      }
      const result = await api("line/readiness?slot=" + slot)
        .catch(error => ({ ready: false, message: error.message }));
      if (closed) return;
      setConfig({ slot, uid: cam.uid, result });
      timer = setTimeout(readiness, result.ready ? 1800 : 800);
    }
    readiness();
    return () => { closed = true; clearTimeout(timer); };
  }, [slot, cam?.uid, check, revision]);

  return {
    data, slot, cam, scanError, setCamera,
    config: check && config?.slot === slot && config.uid === cam.uid ? config.result : null,
    refresh: () => setRevision(n => n + 1),
  };
}
