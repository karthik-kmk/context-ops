import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { ApiResult } from "../../shared/apiResult";
import { useDocumentRead } from "./useDocumentRead";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("polls serially, stops on a terminal result, and aborts a pending poll on unmount", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  type Status = "PENDING" | "READY";
  let resolvePoll!: (result: ApiResult<Status>) => void;
  const request = vi.fn<(signal: AbortSignal) => Promise<ApiResult<Status>>>()
    .mockResolvedValueOnce({ ok: true, data: "PENDING" })
    .mockImplementationOnce(() => new Promise((resolve) => { resolvePoll = resolve; }))
    .mockResolvedValueOnce({ ok: true, data: "PENDING" })
    .mockImplementationOnce(() => new Promise(() => {}));
  const handleProblem = () => false;
  const shouldPoll = (value: Status) => value === "PENDING";
  const { result, rerender, unmount } = renderHook(
    ({ revision }) => useDocumentRead(request, revision, handleProblem, shouldPoll),
    { initialProps: { revision: 0 } },
  );
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(result.current).toEqual({ ok: true, data: "PENDING" });
  expect(request).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
  expect(request).toHaveBeenCalledTimes(2);
  await act(async () => { resolvePoll({ ok: true, data: "READY" }); });
  await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
  expect(result.current).toEqual({ ok: true, data: "READY" });
  expect(request).toHaveBeenCalledTimes(2);
  rerender({ revision: 1 });
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(request).toHaveBeenCalledTimes(4);
  const pending = request.mock.calls[3][0];
  unmount();
  expect(pending.aborted).toBe(true);
  expect(vi.getTimerCount()).toBe(0);
});
