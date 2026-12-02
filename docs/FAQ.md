# FAQ

**Does Isle send my data anywhere?**
No. Models run on your Mac. Isle only goes online when you ask it to, for example when you:
- download a model
- search the MCP Registry
- sign in to a remote connector
- use a remote connector or the web-fetch tool
- click "Check Claude updates"

See [PRIVACY.md](PRIVACY.md).

**Is it related to Claude or Anthropic?**
No. Isle is an independent app that runs open models (Qwen, Gemma, gpt-oss) on your Mac. It isn't affiliated with Anthropic. It can import conversations from Claude, a third-party service, if you choose to.

**How good is it?**
The default model, Qwen3.8-27B, scored 20/20 on Isle's own 20-task agent eval. Its makers report results around Claude Opus 4.6 level on one agentic coding benchmark (SWE-bench Pro, by their own tests). It's slower than a cloud model, and weaker at very long, open-ended work.

**Which Mac do I need?**
Apple Silicon. A 27B model at 4-bit needs about 20 GB of memory with a 32K context. 32 GB of RAM is a practical minimum; 64 GB lets Auto mode keep two models loaded.

**Why does a model show "won't fit"?**
macOS lets the GPU use about 75% of RAM. Isle adds up the model's weights, its working memory for the context and some overhead. If that's more than what's free, after other apps' models, it blocks the load and suggests something: a smaller context, a smaller quant, or closing another app.

**It opened in a browser tab instead of its own window.**
An older Isle was still running. Click the Dock icon again. If the window component is missing, run `Set up Isle.command`.

**Can I use Ollama or LM Studio?**
Yes. Models those apps are serving appear in the picker under "Running in other apps".

**Will Isle ever close Pattern Tutor or another app?**
Never. It only stops model servers it started itself. If another app's memory is in the way, Isle tells you, and you decide whether to close it.

**Where are my chats?**
In `~/Library/Application Support/Isle/chats.db`, with automatic backups in `backups/`.

**Can it see images?**
It always reads the text in pictures on your Mac. Showing the picture itself to a model needs a vision model (such as Gemma 4) and "Enable image understanding", which downloads mlx-vlm into Isle's own folder.

**How do I update Isle?**
Either way works:
- Ask Isle through **✨ Improve**.
- Pull from the repository, then run `uv sync --extra desktop` and `./launcher/make_app.sh`.
