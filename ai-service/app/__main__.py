import logging
import os
from ipaddress import ip_address

import uvicorn

from .main import app


def bind_address() -> tuple[str, int]:
    host = ip_address(os.getenv("AI_HOST", "127.0.0.1"))
    if not host.is_loopback:
        raise ValueError("AI_HOST must be a loopback IP address")
    port = int(os.getenv("AI_PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("AI_PORT must be between 1 and 65535")
    return str(host), port


if __name__ == "__main__":
    host, port = bind_address()
    logging.basicConfig()
    uvicorn.run(app, host=host, port=port, access_log=False)
