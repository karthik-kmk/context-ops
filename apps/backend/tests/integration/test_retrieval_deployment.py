import asyncio
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from test_auth_api import AUTH, OLD, seed_user
from test_database import pytestmark as database_mark
from test_retrieval_evaluation import insert_chunk
from test_search_api import SEARCH
from test_vector_retrieval_pg import corpus as corpus
from test_vector_retrieval_pg import inspector as inspector

from contextops.modules.documents.bge_embedding import BgeEmbedding
from contextops.modules.documents.bge_tokenizer import BgeTokenizer

pytestmark = [
    database_mark,
    pytest.mark.skipif(
        not os.getenv("CONTEXTOPS_DEPLOYMENT_EXPECTED"),
        reason="requires the actual retrieval deployment image on the disposable network",
    ),
]


def test_deployment_image_over_http(corpus, inspector):
    root = Path("/models/bge")
    heading = "Warehouse forklift safety"
    paragraph = "Inspect the forklift brakes and tires before the warehouse shift."

    async def embed():
        model = BgeEmbedding(root)
        try:
            return (await model.embed_documents([f"{heading}\n\n{paragraph}"]))[0]
        finally:
            await model.wait_idle()

    document, version, _ = corpus
    edition = version(document())
    chunk = uuid4()
    insert_chunk(
        inspector,
        edition,
        chunk,
        heading,
        paragraph,
        asyncio.run(embed()),
        BgeTokenizer(root / "tokenizer.json"),
    )
    actor = seed_user()
    address = "http://backend:8000"
    with httpx.Client(base_url=address, timeout=15) as client:
        health = client.get("/health/ready")
        assert health.status_code == 200
        preauth = client.get(f"{AUTH}/csrf").json()["csrf_token"]
        logged_in = client.post(
            f"{AUTH}/login",
            headers={"Origin": address, "X-CSRF-Token": preauth},
            json={"email": actor.email, "password": OLD},
        )
        assert logged_in.status_code == 200, logged_in.text
        csrf = client.get(f"{AUTH}/csrf").json()["csrf_token"]
        for _ in range(2):
            response = client.post(
                SEARCH,
                headers={"Origin": address, "X-CSRF-Token": csrf},
                json={
                    "query": "forklift brakes",
                    "top_k": 1,
                    "filters": {"document_ids": [str(edition[0])]},
                },
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["retrieval_mode"] == "HYBRID"
            assert [hit["chunk_id"] for hit in result["results"]] == [str(chunk)]
            assert result["results"][0]["page_references"] == [1]
            reranked = os.environ["CONTEXTOPS_DEPLOYMENT_EXPECTED"] == "reranked"
            assert result["reranked"] is reranked
            assert result["warnings"] == ([] if reranked else ["RERANKER_UNAVAILABLE"])
