FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir . && \
    pip uninstall -y setuptools wheel pip

RUN useradd --uid 10001 --no-create-home parallax
USER 10001

EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8100/health', timeout=4)"]
CMD ["uvicorn", "parallax_decision.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8100"]
