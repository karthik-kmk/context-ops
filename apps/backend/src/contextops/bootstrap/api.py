from fastapi import FastAPI


def create_app() -> FastAPI:
    return FastAPI(title="ContextOps API", version="0.1.0")
