# Grounded answers over HTTP. No dependencies to install: the package is
# standard library only. Mount your own corpus at /corpus to serve it, or
# run as is to serve the bundled demo corpus.
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY atlas ./atlas
RUN pip install --no-cache-dir . && useradd --create-home atlas
USER atlas

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

# Swap the provider with ATLAS_RAG_PROVIDER and ATLAS_RAG_MODEL, and pass the
# vendor's key as OPENAI_API_KEY or ANTHROPIC_API_KEY.
CMD ["atlas", "rag", "serve", "--host", "0.0.0.0", "--port", "8000"]
