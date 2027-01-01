FROM images.hindsight.ai/hindsight-api:1.4.1
COPY dist/hindsight_access-0.2.0-*.whl /tmp/dist/
RUN uv pip install --python /app/api/.venv/bin/python --offline --no-deps /tmp/dist/*.whl
