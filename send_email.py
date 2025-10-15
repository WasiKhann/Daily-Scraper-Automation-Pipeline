import smtplib
import ssl
import os
import random
import requests
import json
import hashlib
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# --- Settings ---
# Adjustable: How many snippets you want in the email
NUM_SNIPPETS = 5  # Change this to 1, 2, 3...

# --- Load Credentials ---
EMAIL_USER = os.getenv("EMAIL_USER")
EMAIL_PASS = os.getenv("EMAIL_PASS")
EMAIL_RECEIVER = os.getenv("EMAIL_RECEIVER")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# --- Snippet Parsing ---
# Read the entire content of notion.txt
with open("notion.txt", "r", encoding="utf-8") as f:
    content = f.read()

# Normalize line endings
content = content.replace("\r\n", "\n").replace("\r", "\n")
lines = content.split("\n")
snippets = []
current = []

# How points are divided:
# - A snippet / point is any block of lines separated by a line that is exactly ".." on its own.
# - Lines that contain the literal text "add new point" will be ignored and NOT treated as a valid snippet.

# Split by lines that equal ".."
for line in lines:
    if line.strip() == "..":
        if current:
            snippet = "\n".join(current).strip()
            # ignore placeholder markers like "add new point"
            if snippet and snippet.strip().lower() != "add new point":
                snippets.append(snippet)
            current = []
    else:
        current.append(line)
if current:
    snippet = "\n".join(current).strip()
    if snippet and snippet.strip().lower() != "add new point":
        snippets.append(snippet)

if not snippets:
    raise Exception("No snippets found. Check that notion.txt contains separator lines with '..' and that snippets are not all placeholders like 'add new point'.")

print(f"Found {len(snippets)} valid snippet(s).")

# --- Deduplication: avoid repeating the same snippet within 7 days ---
HISTORY_FILE = "sent_history.json"
MAX_AGE_DAYS = 7

def _normalize_text(t: str) -> str:
    # Normalize whitespace and lowercase for consistent hashing
    return " ".join(t.split()).lower()

def _hash_text(t: str) -> str:
    return hashlib.sha256(_normalize_text(t).encode('utf-8')).hexdigest()

# Load history if it exists
history = {}
if os.path.exists(HISTORY_FILE):
    try:
        with open(HISTORY_FILE, 'r', encoding='utf-8') as hf:
            history = json.load(hf)
    except Exception:
        history = {}

now = datetime.utcnow()
eligible = []
skipped_due_to_recent = 0

for s in snippets:
    h = _hash_text(s)
    ts = history.get(h)
    if ts:
        try:
            tdt = datetime.fromisoformat(ts)
        except Exception:
            # if parsing fails, consider it old
            tdt = datetime.min
        if now - tdt <= timedelta(days=MAX_AGE_DAYS):
            skipped_due_to_recent += 1
            continue
    eligible.append((s, h))

if not eligible:
    print(f"No eligible new snippets found (skipped {skipped_due_to_recent} due to 7-day rule). Falling back to all snippets.")
    # Fallback: consider all snippets (still ignoring placeholders)
    eligible = [(s, _hash_text(s)) for s in snippets]

# Choose random N snippets (limit to available number) ensuring uniqueness
def classify_snippet(text: str) -> str:
    """Classify a snippet into 'names', 'major_sins', or 'other'.

    Heuristics used:
    - 'major_sins' if the snippet contains the phrase 'Major Sins' or starts with 'Allah says' and includes 'Major Sins'
    - 'names' if several lines start with a number plus an Arabic-style name (Al- / Ar-) or many tokens begin with 'Al'/'Ar'
    - otherwise 'other'
    """
    t = text.lower()
    if 'major sins' in t or ('allah says' in t and 'major sins' in t):
        return 'major_sins'

    import re
    # Count lines that look like: number + space + name (e.g. "1 Ar-Rahmaan" or "91 Ad-Dhaarr")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    numbered_space_lines = 0
    numbered_dash_lines = 0
    for ln in lines:
        if re.match(r'^\d+\s+', ln):
            numbered_space_lines += 1
        if re.match(r'^\d+\s*-\s*', ln):
            numbered_dash_lines += 1

    # If we see numbered-dash lines and the preface text, classify as major_sins
    if numbered_dash_lines >= 1 and ('major sins' in t or 'allah says' in t):
        return 'major_sins'

    # If multiple lines start with a number followed by a space, treat as names list
    if numbered_space_lines >= 2:
        return 'names'

    return 'other'

# Group eligible snippets by category
category_buckets = {}
for s, h in eligible:
    cat = classify_snippet(s)
    category_buckets.setdefault(cat, []).append((s, h))

# Decide which category to use for this email. If multiple categories exist, choose one at random
# among the categories that are either 'names' or 'major_sins' if present; otherwise pick any.
preferred = [c for c in ('major_sins', 'names') if c in category_buckets]
if preferred:
    chosen_category = random.choice(preferred)
else:
    # fallback to any available category
    chosen_category = random.choice(list(category_buckets.keys()))

bucket = category_buckets.get(chosen_category, [])
if not bucket:
    # fallback: flatten eligible
    bucket = eligible

# Pick from the chosen category only
chosen_pairs = random.sample(bucket, min(NUM_SNIPPETS, len(bucket)))
selected_snippets = [p[0] for p in chosen_pairs]

print(f"Selected category for this email: {chosen_category}")

# Update history with chosen snippets
for _, h in chosen_pairs:
    history[h] = now.isoformat()

# Prune history entries older than 30 days to keep file small
try:
    cutoff = now - timedelta(days=30)
    pruned = {k: v for k, v in history.items() if datetime.fromisoformat(v) >= cutoff}
    with open(HISTORY_FILE, 'w', encoding='utf-8') as hf:
        json.dump(pruned, hf, indent=2, ensure_ascii=False)
except Exception:
    # best-effort; ignore write errors
    pass

# Join them for the email body AND Telegram message
full_message_content = "\n\n---\nIn other news...\n\n".join(selected_snippets)

# --- Send Email ---
if EMAIL_USER and EMAIL_PASS and EMAIL_RECEIVER:
    print("\nPreparing to send email...")
    msg = MIMEMultipart()
    msg["From"] = EMAIL_USER
    msg["To"] = EMAIL_RECEIVER
    msg["Subject"] = "\ud83c\udf19 Your Daily Islamic Reminder"
    msg.attach(MIMEText(full_message_content, "plain"))

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
            server.login(EMAIL_USER, EMAIL_PASS)
            server.sendmail(EMAIL_USER, EMAIL_RECEIVER, msg.as_string())
        print("Email sent successfully.")
        print("Sent content:\n")
        print(full_message_content)
    except Exception as e:
        print(f"Failed to send email: {e}")
else:
    print("Email credentials not found. Skipping email.")

# --- Send Telegram Message ---
if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
    print("\nPreparing to send Telegram message...")
    # Use the same full content for Telegram
    telegram_message = full_message_content

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    params = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": telegram_message,
        "parse_mode": "Markdown"
    }

    try:
        response = requests.get(url, params=params)
        if response.status_code == 200:
            print("Telegram message sent successfully.")
            print("Sent content:\n")
            print(telegram_message)
        else:
            print(f"Failed to send Telegram message. Status: {response.status_code}, Response: {response.text}")
    except Exception as e:
        print(f"Failed to send Telegram message: {e}")
else:
    print("Telegram credentials not found. Skipping Telegram message.")

