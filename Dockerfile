FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY main.py ./
COPY wager_bot ./wager_bot
COPY utils ./utils
COPY data ./data
COPY bonus_message.json cooldowns.json daily_submissions.json ./

EXPOSE 10000

CMD ["python", "-u", "-m", "wager_bot"]
