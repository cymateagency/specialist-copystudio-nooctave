#!/bin/bash
# Cymate copy terminal: one-time setup on a Mac (no GitHub or Vercel account needed). Safe to run again.
# Double-click it. If the Mac says it can't be opened, right-click it > Open > Open.
cd "$(dirname "$0")" || exit 1
DIR="$(pwd)"
say() { printf "\n== %s\n" "$1"; }; ok() { printf "   OK  %s\n" "$1"; }; bad() { printf "   !!  %s\n" "$1"; }
finish() { printf "\n"; read -n 1 -s -r -p "Press any key to close."; exit "${1:-0}"; }

printf "\nCymate copy terminal setup\n"

say "Python"
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v $c >/dev/null && $c -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then PY=$c; break; fi
done
if [ -z "$PY" ]; then
  if command -v brew >/dev/null; then brew install python@3.12 && PY=python3.12
  else bad "Install Python 3.12 from https://www.python.org/downloads/ then double-click this again."; finish 1; fi
fi
ok "$($PY --version)"

say "Python packages (about a minute)"
[ -x .venv/bin/python ] || $PY -m venv .venv || { bad "Couldn't set up Python. Send Jairo a screenshot."; finish 1; }
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt || { bad "Installing the packages failed. Send Jairo a screenshot."; finish 1; }
mkdir -p .venv/Scripts && ln -sf ../bin/python .venv/Scripts/python.exe   # the commands in CLAUDE.md use the Windows path
ok "Installed"

say "Claude Code"
export PATH="$HOME/.local/bin:$PATH"
command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash
command -v claude >/dev/null && ok "Claude Code ready" || bad "Install Claude Code from https://claude.com/claude-code"

say "Team database (so copy you save shows on the website)"
if ! grep -q '^DATABASE_URL=' .env.copystudio 2>/dev/null; then
  printf "   Paste the team database link Jairo sent you (it starts with postgres; it won't show as you paste), then press Enter.\n   (Just press Enter to skip: copy is then saved on this Mac only.)\n   > "
  read -r -s VAL; printf "\n"
  VAL="$(printf "%s" "$VAL" | tr -d '[:space:]')"
  if [ -z "$VAL" ]; then
    bad "Skipped. Copy works, but it's saved on this Mac only. Double-click this again to add the link later."
  elif [[ "$VAL" != postgres* ]]; then
    bad "That doesn't look like the database link. Double-click this again and paste it."; finish 1
  else
    printf "DATABASE_URL=%s\n" "$VAL" > .env.copystudio && chmod 600 .env.copystudio
  fi
fi
if grep -q '^DATABASE_URL=' .env.copystudio 2>/dev/null; then
  if .venv/bin/python scripts/terminal.py clients 2>&1 | grep -q '"error"'; then bad "The database didn't answer. Check the link with Jairo."
  else ok "Connected to the team database"; fi
fi

say "Shortcut"
cat > "$HOME/Desktop/Copy Terminal.command" <<EOS
#!/bin/bash
cd "$DIR" && export PATH="\$HOME/.local/bin:\$PATH" && claude
EOS
chmod +x "$HOME/Desktop/Copy Terminal.command"; ok "Desktop shortcut: Copy Terminal"

printf "\nDone. Double-click 'Copy Terminal' on your desktop, then type  /copy <client> <campaign brief>\n"
finish 0
