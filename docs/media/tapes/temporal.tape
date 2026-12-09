Source docs/media/tapes/settings.tape

Output docs/media/temporal.gif

Hide
Type `cd "$(mktemp -d)" && python3.12 -m venv .venv && source .venv/bin/activate && export PS1='$ ' && pip install -q pdm-memory`
Enter
Wait+Line@180s /\$ ?$/
Type `clear`
Enter
Sleep 500ms
Show

Type "# Memories carry when things happen and when they are due"
Enter
Type "python -m pdm_memory.examples.temporal_recall_demo | less"
Enter
Sleep 5s
Space
Sleep 5s
Space
Sleep 5s
Type "q"
Sleep 1s
