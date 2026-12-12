import sys
from enum import IntEnum

from .storage import PDF_MAX_PAGES


class PdfCheck(IntEnum):
    VALID = 0
    MALFORMED = 10
    ENCRYPTED = 11
    PAGE_LIMIT = 12
    NO_TEXT = 13
    RESOURCE_LIMIT = 14


def main() -> PdfCheck:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    memory_limit = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    from pypdf import PdfReader

    try:
        reader = PdfReader(sys.stdin.buffer, strict=True)
        if reader.is_encrypted:
            return PdfCheck.ENCRYPTED
        if len(reader.pages) > PDF_MAX_PAGES:
            return PdfCheck.PAGE_LIMIT
        if any(page.extract_text().strip() for page in reader.pages):
            return PdfCheck.VALID
        return PdfCheck.NO_TEXT
    except MemoryError:
        return PdfCheck.RESOURCE_LIMIT
    except Exception:
        # The child reports fixed status codes for parser failures.
        return PdfCheck.MALFORMED


if __name__ == "__main__":
    sys.exit(main())
