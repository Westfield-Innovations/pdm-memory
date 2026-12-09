Source docs/media/tapes/settings.tape

Output docs/media/install.gif

Hide
Type `cd "$(mktemp -d)" && python3.12 -m venv .venv && source .venv/bin/activate && export PS1='$ '`
Enter
Wait+Line@180s /\$ ?$/
Type `clear`
Enter
Sleep 500ms
Show

Type "# Install PDM from PyPI"
Enter
Type "pip install -q pdm-memory"
Enter
Sleep 500ms
Hide
Wait+Line@180s /\$ ?$/
Show
Sleep 500ms
Type "# Run the hello-world example (Space for the next page)"
Enter
Type "python -m pdm_memory.examples.hello_pdm | less"
Enter
Sleep 5s
Space
Sleep 5s
Type "q"
Sleep 1s
