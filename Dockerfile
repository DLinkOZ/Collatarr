FROM python:3.12-slim
WORKDIR /collatarr
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY entrypoint.sh .
COPY app ./app
ENV CONFIG_DIR=/config PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /config
EXPOSE 7171
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:7171/api/health', timeout=4)"]
ENTRYPOINT ["sh", "/collatarr/entrypoint.sh"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "7171"]
