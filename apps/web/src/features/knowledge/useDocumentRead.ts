import { useEffect, useState } from "react";

import { requestResult } from "../../shared/apiResult";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";

export type SessionProblem = (problem: ProblemDetails) => boolean;

export function useDocumentRead<T>(
  request: (signal: AbortSignal) => Promise<ApiResult<T>>,
  revision: number | string,
  onSessionProblem: SessionProblem,
  shouldPoll?: (data: T) => boolean,
) {
  const [loaded, setLoaded] = useState<{
    request: typeof request; revision: number | string; result: ApiResult<T>;
  } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = 2000;

    async function read() {
      const result = await requestResult(() => request(controller.signal));
      if (controller.signal.aborted || (!result.ok && onSessionProblem(result.problem))) return;
      setLoaded({ request, revision, result });
      if (result.ok && shouldPoll?.(result.data)) {
        timer = setTimeout(() => void read(), delay);
        delay = Math.min(delay * 2, 15000);
      }
    }

    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [request, revision, onSessionProblem, shouldPoll]);

  return loaded?.request === request && loaded.revision === revision ? loaded.result : null;
}
