# VoiceGuard — reproducible runtime image.
#   docker build -t voiceguard .
#   docker run --rm voiceguard                         # runs the end-to-end sample demo (default)
#   docker run --rm -p 8000:8000 voiceguard serve --host 0.0.0.0
#   docker run --rm -p 8501:8501 voiceguard dashboard --host 0.0.0.0
#   docker run --rm --entrypoint python voiceguard -m pytest   # run the test suite in the image
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VOICEGUARD_DB=/data/voiceguard.db

WORKDIR /app

# Exact, fully pinned dependency set (direct + transitive) first, for layer caching.
COPY requirements.lock ./
RUN pip install -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
COPY data ./data
COPY docs ./docs
COPY scripts ./scripts
COPY tests ./tests
COPY .streamlit ./.streamlit
RUN pip install --no-deps -e . \
    && useradd --create-home --uid 10001 voiceguard \
    && mkdir -p /data /app/output \
    && chown -R voiceguard /data /app/output

USER voiceguard
EXPOSE 8000 8501
ENTRYPOINT ["python", "-m", "voiceguard"]
CMD ["demo"]
