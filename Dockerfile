FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements-hosted.txt .
RUN python -m pip install --no-cache-dir -r requirements-hosted.txt

COPY *.py topics.json extended_aliases.json GDELT_Historical_Memory_Report.docx ./
COPY public/ public/
COPY web/ web/
COPY data/extended/GDELT_Extended_Evidence.zip data/extended/
COPY data/extended/reference/ data/extended/reference/
RUN python catalog.py && python build_site.py \
    && mkdir /data && chown 10001:10001 /data

USER 10001:10001
EXPOSE 8080
CMD ["python", "hosted.py", "--listen", "0.0.0.0", "--data", "/data"]
