#!/usr/bin/env bash
# start.sh - install playwright browsers then run main
python -m pip install --upgrade pip
pip install -r requirements.txt
# install browsers (chromium)
python -m playwright install chromium
# run main
python main.py
