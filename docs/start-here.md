# Start Here — No Programming Experience Needed

You don't need to be a programmer to use our technology. You don't need to know what any of the folders or files in this repository are. You don't need to have ever opened anything called a "terminal" before.

This page exists for exactly one reason: to take you from your normal, everyday computer screen to having our technology working for you — one small step at a time, with nothing skipped and nothing assumed.

There are three short videos below. Watch them in order. Each one is under a minute and a half, and the written steps are repeated underneath in case you'd rather read than watch.

> **Note:** the videos were recorded on a Mac. The steps on Windows are slightly different; a Windows version is coming. If you're on Windows and get stuck, see [Getting help](#getting-help).

---

## 🎥 Video 1 — Install Python (about 1 minute)

Our technology is built on Python, which is free. Most computers either don't have it, or have a version that's too old. This video installs the right one. It's all clicking — you won't type anything.

https://github.com/user-attachments/assets/b9f3b590-34ba-4b5a-8760-32e53d230509

*(Can't play it here? [Download the video instead](media/install-python.mp4).)*

**The same steps in writing:**

1. Open your web browser and go to **python.org**
2. Hover over the **Downloads** menu at the top
3. Click the big yellow **Download Python** button
4. Wait for it to finish downloading
5. Click the downloaded file to open the installer
6. Click **Continue → Continue → Agree → Install**
7. Enter your computer's password — the same one you use to unlock it. (This is not an Apple ID. Your password is never sent anywhere; your computer is just checking it's really you.)
8. Wait for **"The installation was successful"**, then click **Close**

That's it. Nothing else to configure.

---

## 🎥 Video 2 — Install our technology (about 30 seconds)

Now we use a terminal. A terminal is just a plain window where you type words instead of clicking icons. It's already on your computer — nothing to download. It looks empty and a little intimidating the first time, which is completely normal.

https://github.com/user-attachments/assets/389b6b8a-ac1d-4935-8962-3260fe0b7f5a

*(Can't play it here? [Download the video instead](media/install-pdm-memory.mp4).)*

**The same steps in writing:**

1. Press `Cmd` + `Space`, type `terminal`, and press **Enter**. A window opens with a blinking cursor — that's the terminal.
2. Type this exactly (or copy and paste it):

   ```
   pip3 install pdm-memory
   ```

3. Press **Enter**
4. Lines of text will scroll by on their own. That's your computer downloading and setting things up. Don't type anything while it's working — this usually takes a few seconds to a minute.
5. When it's finished, look for a line like:

   ```
   Successfully installed pdm-memory-0.2.8
   ```

   That line is your confirmation. It worked.

---

## 🎥 Video 3 — See it actually working (about 30 seconds)

Installing something doesn't show you much. This video runs a small built-in example so you can see the technology do real work: it saves a few facts, then answers a question using them.

https://github.com/user-attachments/assets/7c1ba14e-c09d-43bb-9982-d2c8ce69c154

*(Can't play it here? [Download the video instead](media/install-check.mp4).)*

**The same steps in writing:**

1. In that same terminal window, type:

   ```
   python3 -m pdm_memory.examples.hello_pdm
   ```

2. Press **Enter**
3. You'll see the example store some facts, then recall the one that answers the question — along with a report explaining *why* it picked that one.

If you got this far, everything is installed and working.

---

## If something went wrong

**You see red text saying `No matching distribution found for pdm-memory`.**

This almost always means your computer's Python is too old — it doesn't mean you typed anything wrong. Go back to Video 1 and install Python, then try Video 2 again.

**You see `command not found: pip3`.**

Python isn't installed yet, or the terminal hasn't noticed it. Close the terminal window, open a new one, and try again. If it still says that, go back to Video 1.

**Something else, or your screen doesn't match the video.**

Computers vary, and this is not your fault. See [Getting help](#getting-help) below.

## Getting help

Stuck on any step? Reach out at [azus.ai/support](https://azus.ai/support). Tell us which step you were on and what you see on your screen — a screenshot helps a lot, and you can send one without explaining anything technical.
