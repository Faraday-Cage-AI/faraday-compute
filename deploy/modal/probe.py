"""Deploy from a trusted cloud runner. This app cannot allocate a GPU."""

import modal

app = modal.App("faraday-probe")
image = modal.Image.debian_slim(python_version="3.12").pip_install("fastapi[standard]==0.165.1")


@app.function(image=image, min_containers=0, max_containers=1, timeout=15, retries=0)
@modal.fastapi_endpoint(method="GET", requires_proxy_auth=True)
def check():
    return {"service": "faraday-probe", "version": 1, "gpu": False}
