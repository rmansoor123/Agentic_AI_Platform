# Runs analysis code that nobody has vetted (TOOL-F14, INFRA-F08). Its container has no network at all; work arrives through
# a socket file. See ADR-0033.
FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir pandas==2.2.3 numpy==2.1.3
COPY runner.py /runner.py
CMD ["python", "-I", "/runner.py"]
