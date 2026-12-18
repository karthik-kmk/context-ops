import { useEffect, useState, type ReactNode } from "react";
import type { ApiResult } from "../../shared/apiResult";
import { useAuthSession } from "../auth/AuthSession";

type Props<T> = {
  load: (signal: AbortSignal) => Promise<ApiResult<T>>;
  active: (data: T) => boolean;
  children: (data: T) => ReactNode;
  paused?: boolean;
};

export function Resource<T>({ load, active, children, paused }: Props<T>) {
  const { handleSessionProblem } = useAuthSession();
  const [result, setResult] = useState<ApiResult<T>>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (paused) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    let remaining = 30;
    async function read() {
      const response = await load(signal);
      if (signal.aborted) return;
      if (!response.ok && handleSessionProblem(response.problem)) return;
      setResult(response);
      if (response.ok && active(response.data) && remaining-- > 0) {
        timer = window.setTimeout(() => void read(), 5000);
      }
    }
    void read();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [load, active, handleSessionProblem, revision, paused]);

  if (!result) return <p role="status">Loading actions…</p>;
  if (result.ok) return children(result.data);
  return <div role="alert">
    {result.problem.status === 404 ? "Action unavailable." : "Could not load actions."}{" "}
    <button onClick={() => { setResult(undefined); setRevision(n => n + 1); }}>Retry</button>
  </div>;
}
