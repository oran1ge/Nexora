import { useCallback, useEffect, useRef, useState } from "react";
import type { ToastMessage } from "../components/ToastRegion";

export function useToasts() {
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const idRef = useRef(0);
  const timersRef = useRef(new Set<number>());

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const notify = useCallback(
    (text: string, tone: ToastMessage["tone"] = "neutral") => {
      const id = ++idRef.current;
      setToasts((current) => [...current.slice(-3), { id, text, tone }]);
      const timer = window.setTimeout(() => {
        timersRef.current.delete(timer);
        dismiss(id);
      }, 4200);
      timersRef.current.add(timer);
    },
    [dismiss],
  );

  useEffect(
    () => () => {
      timersRef.current.forEach((timer) => window.clearTimeout(timer));
      timersRef.current.clear();
    },
    [],
  );

  return { toasts, notify, dismiss };
}
