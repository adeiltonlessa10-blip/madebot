# MadeBot - servidor webhook do WhatsApp
# A plataforma de nuvem (Render, Railway, Fly.io etc.) termina o HTTPS e
# encaminha para a porta definida em PORT. Cadastre na Meta a URL publica
# https://SEU-DOMINIO/webhook
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .
COPY madebot ./madebot

# Nao rodar como root
RUN useradd --create-home madebot
USER madebot

ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "python3 bot.py --whatsapp"]
