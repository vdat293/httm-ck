import { useEffect, useState } from "react";
import { api } from "./lineApi.js";

// Keep locating visible shapes while the scanner retries a decode or the arm holds a parcel.
export function useCameraOverlay(slot, uid, enabled) {
  const [overlay, setOverlay] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setOverlay(null);
      return;
    }
    let closed = false, timer, expiry, after;
    async function poll() {
      if (!document.hidden) {
        const start = performance.now();
        const query = "detach/live?detector=yolo&overlay_only=true&slot=" + slot +
          (after ? "&after=" + after : "");
        const frame = await api(query).catch(() => null);
        if (closed) return;
        if (frame?.status === "ready" && frame.camera_uid === uid && performance.now() - start < 600) {
          after = frame.frame_time;
          setOverlay(frame);
          clearTimeout(expiry);
          expiry = setTimeout(() => setOverlay(null), 650);
        } else if (frame?.status !== "unchanged") {
          setOverlay(null);
        }
      }
      timer = setTimeout(poll, document.hidden ? 1200 : 135);
    }
    poll();
    return () => {
      closed = true;
      clearTimeout(timer);
      clearTimeout(expiry);
    };
  }, [slot, uid, enabled]);
  return enabled && overlay?.slot === slot && overlay.camera_uid === uid ? overlay : null;
}
