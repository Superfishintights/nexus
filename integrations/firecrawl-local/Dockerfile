FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --chmod=0555 firecrawl-local /usr/local/bin/firecrawl-local
COPY --chmod=0444 worker.py /app/worker.py
COPY --chmod=0444 __init__.py crawl.py /app/nexus_tools_web/
WORKDIR /app
ENV FIRECRAWL_CLOUD=off FIRECRAWL_LOCAL_BROWSER=never HOME=/tmp
USER 1000:1000
RUN firecrawl-local --version && python3 -B -c "import worker"
CMD ["python3", "-B", "-u", "worker.py"]
