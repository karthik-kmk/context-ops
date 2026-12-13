class LLMError(Exception):
    """Safe provider failure, without provider payloads."""


class LLMTimeout(LLMError):
    pass


class InvalidResponse(LLMError):
    pass
