Source docs/media/tapes/settings.tape

Output docs/media/contradictions.gif

Hide
Type `cd "$(mktemp -d)" && python3.12 -m venv .venv && source .venv/bin/activate && export PS1='$ ' && pip install -q pdm-memory`
Enter
Wait+Line@180s /\$ ?$/
Type `clear`
Enter
Sleep 500ms
Show

Type "# A fact that contradicts what is stored gets caught"
Enter
Type "python -m pdm_memory.examples.handling_contradictions | less"
Enter
Sleep 5s
Space
Sleep 5s
Space
Sleep 5s
Type "q"
Sleep 1s
