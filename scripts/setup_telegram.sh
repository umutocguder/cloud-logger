#!/bin/bash
# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.
#
# Interactive local setup:
# 1. Stores TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID securely in macOS Keychain.
# 2. Optionally sets the same secrets on the private `umutocguder/project-doctor` repo.
# 3. Installs & starts the 5-minute Customer Watchdog and on-demand Telegram Status Bot LaunchAgents.

set -euo pipefail

echo "=== 11Hopem Telegram Alarm & Durum Botu Kurulumu ==="
echo "Token ve Chat ID yalnizca macOS Keychain'e (ve istersen private GitHub Secrets'a) yazilir."
echo ""

read -r -s -p "Telegram Bot Token (@BotFather'dan alinan): " BOT_TOKEN
echo ""
read -r -p "Telegram Chat ID (yalnizca senin kullanici ID'n): " CHAT_ID

if [ -z "$BOT_TOKEN" ] || [ -z "$CHAT_ID" ]; then
  echo "Hata: Token ve Chat ID bos olamaz."
  exit 1
fi

security add-generic-password -U -a "$USER" -s "11hopem-telegram-bot-token" -w "$BOT_TOKEN"
security add-generic-password -U -a "$USER" -s "11hopem-telegram-chat-id" -w "$CHAT_ID"
echo "OK: Keychain kaydi tamamlandi."

if command -v gh >/dev/null 2>&1; then
  read -r -p "Private project-doctor reposuna GitHub Secrets olarak da eklensin mi? (e/H): " SYNC_GH
  if [[ "$SYNC_GH" =~ ^[eEyY]$ ]]; then
    printf "%s" "$BOT_TOKEN" | gh secret set TELEGRAM_BOT_TOKEN -R umutocguder/project-doctor
    printf "%s" "$CHAT_ID" | gh secret set TELEGRAM_CHAT_ID -R umutocguder/project-doctor
    echo "OK: GitHub Secrets (umutocguder/project-doctor) guncellendi."
  fi
fi

mkdir -p "$HOME/Library/Logs/cloud-logger" "$HOME/Library/LaunchAgents"

WATCHDOG_PLIST="$HOME/Library/LaunchAgents/com.11hopem.customer-watchdog.plist"
cat > "$WATCHDOG_PLIST" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.11hopem.customer-watchdog</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/umut/Job/personal/cloud-logger/scripts/run_customer_watchdog.sh</string>
    </array>
    <key>StartInterval</key>
    <integer>300</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/umut/Library/Logs/cloud-logger/customer_watchdog.out.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/umut/Library/Logs/cloud-logger/customer_watchdog.err.log</string>
</dict>
</plist>
EOF

BOT_PLIST="$HOME/Library/LaunchAgents/com.11hopem.telegram-status-bot.plist"
cat > "$BOT_PLIST" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.11hopem.telegram-status-bot</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/umut/Job/personal/cloud-logger/scripts/run_telegram_bot.sh</string>
    </array>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>30</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/umut/Library/Logs/cloud-logger/telegram_bot.out.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/umut/Library/Logs/cloud-logger/telegram_bot.err.log</string>
</dict>
</plist>
EOF

UID_NUM=$(id -u)
launchctl bootout "gui/$UID_NUM/com.11hopem.customer-watchdog" 2>/dev/null || true
launchctl bootout "gui/$UID_NUM/com.11hopem.telegram-status-bot" 2>/dev/null || true
launchctl bootstrap "gui/$UID_NUM" "$WATCHDOG_PLIST"
launchctl bootstrap "gui/$UID_NUM" "$BOT_PLIST"

echo "OK: LaunchAgent servisleri baslatildi."
echo "Test mesaji gonderiliyor..."
cd /Users/umut/Job/personal/cloud-logger
/usr/bin/python3 -c 'from src.telegram_notifier import send_telegram_message; ok = send_telegram_message("✅ <b>11Hopem Alarm & Durum Botu aktif!</b>\nKomutlar icin /yardim yazabilirsin."); print("Telegram test:", "BASARILI" if ok else "BASARISIZ")'
