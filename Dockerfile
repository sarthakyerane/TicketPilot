FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_HOST=0.0.0.0

WORKDIR /app

# Install Python deps first (layer cache)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY . .

RUN useradd --create-home ticketpilot && chown -R ticketpilot:ticketpilot /app
USER ticketpilot

# Expose both API and UI ports
EXPOSE 8000 8501

# Default: start both services via a shell script
CMD ["python", "run.py"]
