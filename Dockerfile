FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CAREER_INTEL_HOSTED_MODE=1 \
    PORT=8501

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml streamlit_app.py ./
COPY .streamlit ./.streamlit
COPY src ./src
COPY directories ./directories
COPY examples ./examples

RUN pip install --no-cache-dir --no-deps .

EXPOSE 8501

CMD ["sh", "-c", "streamlit run streamlit_app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true"]
