# Local generation smoke

[Ollama qwen3:4b](https://ollama.com/library/qwen3:4b) is Apache 2.0,
Q4_K_M, 2.5 GB. The [registry manifest](https://registry.ollama.ai/v2/library/qwen3/manifests/4b)
had 2,497,293,444 bytes of layers and SHA-256
`359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7`.
Tags can move. Compare the installed digest before inference.

Start native Windows Ollama with `ollama serve` if the desktop app is not already
serving. In another PowerShell run `ollama pull qwen3:4b` only with download
approval. CPU inference is fine. Check the installed digest with

```powershell
(Invoke-RestMethod http://localhost:11434/api/tags).models |
  Where-Object name -eq 'qwen3:4b' | Select-Object name,digest,size,details
```

For Docker Desktop set the backend container's OLLAMA_BASE_URL to
`http://host.docker.internal:11434`. Check /api/tags from inside the container.
If loopback is unreachable, restrict inbound TCP 11434 to the trusted Docker
network in Windows Firewall before restarting native Ollama with OLLAMA_HOST
bound to a Docker-reachable host address. Keep it off public networks and the LAN.

From apps/backend in PowerShell run

```powershell
ollama ps
@'
import asyncio
from time import perf_counter
from pydantic import BaseModel
from contextops.bootstrap.llm import LLMSettings, open_llm
from contextops.shared.llm.schemas import LLMRequest, Message, TextDelta

class Answer(BaseModel):
    ok: bool

async def main():
    async with open_llm(LLMSettings()) as model:
        request = LLMRequest(messages=(Message(role="user", content='Return {"ok":true}'),), output_type=Answer)
        for _ in range(2):
            start = perf_counter()
            result = await model.generate(request)
            print(result.structured, perf_counter() - start)
        async for event in model.stream(LLMRequest(messages=(Message(role="user", content="Say hello"),))):
            if isinstance(event, TextDelta):
                print(event.text, end="", flush=True)

asyncio.run(main())
'@ | .venv/Scripts/python -
ollama ps
```

Expect two validated ok=True results with elapsed seconds and a streamed greeting.
Only label the first run cold if the model was unloaded beforehand.
Check processor and memory in ollama ps. An absent model should raise LLMError
during startup without a pull or fallback. No database is needed.

## Stateless Ask

With the retrieval Compose overlay running, the backend defaults to
`http://host.docker.internal:11434`. Configure OLLAMA_BASE_URL, LLM_MODEL,
LLM_CONCURRENCY and LLM_TIMEOUT_SECONDS on the backend as needed.
The first request with selected evidence checks Ollama. Health and Search
do not require it. Ask allows 10 calls per minute within the employee limit.

Include the exact Swagger origin in AUTH_ALLOWED_ORIGINS. In Swagger call
GET /api/v1/auth/csrf, supply its token as X-CSRF-Token on login, then
fetch a fresh token and send it on POST /api/v1/knowledge/ask. Use a known document topic,
for example `{"question":"What checks are required?","filters":{"visibility":"COMPANY"}}`.
Expect 200 with numbered source citations for supported claims. Check an
unrelated question for INSUFFICIENT_EVIDENCE and empty citations. A blank
question returns 422. With evidence but Ollama offline, expect 503
LLM_UNAVAILABLE while /knowledge/search still works.
