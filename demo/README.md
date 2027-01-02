# How the demo video is made

The video is built by GitHub Actions ([demo-video.yml](../.github/workflows/demo-video.yml)), so it can be made again whenever the product changes. Nothing is filmed by hand.

| Step | What happens | Where |
|---|---|---|
| Record | The cluster demo runs on a real Kubernetes cluster. It saves the approval pages, the cluster's refusal and the timings. | [deploy/kind/demo.py](../deploy/kind/demo.py) |
| Speak | An open text-to-speech model, [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), reads the script. | [narration.yaml](narration.yaml), [narrate.py](narrate.py) |
| Draw | A browser draws each frame from the timing of the spoken sentences. | [stage.html](stage.html), [stage.js](stage.js), [render.mjs](render.mjs) |
| Join | Picture, voice, captions and a quiet background chord become one file. | [assemble.py](assemble.py) |

## What is real and what is not

- **Real:** the Kubernetes cluster, the database with its 1,000 orders, the decisions, the approval pages, the refusal message and the number of seconds until the undo.
- **Scripted:** the agent's requests and the approver's clicks. They are the same on every run.
- **Shortened:** waiting time. The pointer on the page is drawn; the approval behind it went through the same form.
- **From another run:** the scores and the bad repair of the open model `qwen3:8b`. They come from the [Pipeline Doctor scores](https://github.com/mohammedusamakazi/pipeline-doctor/blob/main/docs/results.md#how-a-real-model-did).
- **The voice is computer-made.**

## Change it

Edit `narration.yaml` for the words and `stage.html` for the pictures. In `stage.html`, `data-in="2+0.4"` means 0.4 seconds after the scene's second sentence starts. Open a pull request, and the workflow attaches the new video to its run.
