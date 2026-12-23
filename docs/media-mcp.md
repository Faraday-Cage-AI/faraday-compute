# Preview labeled media in MCP

Enable `preview_media` on a trusted, single-workspace [stdio host](workspace-mcp.md).
The tool converts approved files to **text examples**. It never infers an answer,
trains on pixels or video frames, or uploads the original files. The MCP client
receives the extracted text and labels. Use only files cleared for that client.
Keep the folder private and separate for each workspace and evidence type.

## Configure the host

1. Put the files and one UTF-8 `media.csv` in a dedicated folder. Use plain
   filenames. The host rejects subdirectories, links and nonregular files.
2. Set `FARADAY_MCP_MEDIA_DIR` to the folder's absolute physical path and restart
   the server. Leave it unset to disable this tool. The default evidence kind
   is `customer`. Set `FARADAY_MCP_MEDIA_KIND=synthetic` only for an entirely
   synthetic folder. The MCP caller cannot override the path or classification.
3. Install the local tools for the inputs in your batch. Keep executables on
   the server's trusted `PATH`.

| Input | Required locally | What becomes the prompt |
| --- | --- | --- |
| UTF-8 TXT | Python | File text |
| PDF up to 24 pages | Poppler `pdftotext`, `pdfimages`, `pdftoppm` and English Tesseract | Embedded text plus OCR for scans |
| PNG, JPEG, TIFF, WebP | FFmpeg and Tesseract with English data | OCR of the first image |
| AIFF, WAV, MP3, FLAC, OGG, M4A, MP4, MOV, WebM | FFmpeg and the optional `speech` extra in the MCP server's Python environment | Transcript of English speech |

For hosts that take recordings, install both extras on each upgrade. From a built
checkout run `uv sync --locked --no-dev --extra mcp --extra speech`. For a wheel
use `python -m pip install './faraday_compute-0.1.0-py3-none-any.whl[mcp,speech]'`.
The speech extra pins `faster-whisper==1.2.1`. Text, image and PDF previews work
without this dependency.

Preload the `Systran/faster-whisper-tiny.en` model and tokenizer in the host user's
default Hugging Face cache before transcribing. Run this offline check with the
same Python and home directory as the MCP process after each upgrade.

```sh
HF_HUB_OFFLINE=1 python -I - <<'PY'
import shutil
from pathlib import Path
from faster_whisper import WhisperModel
from faster_whisper.utils import download_model

if not shutil.which("ffmpeg"):
    raise SystemExit("Install FFmpeg on the server PATH")
path = download_model("tiny.en", local_files_only=True)
if not (Path(path) / "tokenizer.json").is_file():
    raise SystemExit("Preload the tiny.en tokenizer")
WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)
PY
```

Restart the server and try one labeled recording alongside two other groups.
Extraction runs offline on CPU.
Check OCR against the original PDF, especially on mixed pages. Keep related pages or
recordings in the same group. For silent video, provide a reviewed text description.

## Review the result

```csv
file,group,answer
request.txt,case-1,repair
question.png,case-2,sales
call.wav,case-3,shipping
```

Use one approved answer per record for supervised fine-tuning (SFT). For preference
training (DPO), add a `rejected` column with a different reviewed alternative per
record. Incomplete pairs stay out of training. At least three independent groups
must remain after cleanup.

Call `preview_media` with `{"approve_local_extraction":true}` once the user has
approved sharing the extracted text. Inspect `local_extractions`, `recommendation`
and `excluded_records`. Record numbers count data rows starting at one, excluding
the header. Follow `next_offset` with `review_data` and the same `preview_id`.
Compare transcripts, OCR and labels to the originals. Check for private information
even if automated checks passed. Correct the originals and preview again when
needed. Saving on a write-enabled workspace requires separate approval.

If you plan to save company examples to customer compute, first check the
project and account in `training_catalog`. Include `compute.profile_sha256`
as `profile_sha256` alongside `approve_local_extraction` in `preview_media`.
This reads the catalog and keeps the extracted rows on the MCP host. Verify
`save_destination` before approving `save_data`. Repeat the preview and review
if the profile changed. For a supervised-only profile, omit the `rejected`
column. A [reviewed AWS pairs profile](customer-compute.md#use-reviewed-preference-pairs-on-aws)
can also save labeled pairs for DPO. The offline preview server has no
compute destination or save step.

A batch allows 64 records, 16 MiB per media file and 64 MiB total, with 1 MiB
each for the manifest and extracted JSON. Each prompt needs 1–4,000 characters
and each label allows up to 1,000. Use images up to 16 megapixels and recordings
up to six minutes. A decoder has 45 seconds and a batch has two minutes.
Split the batch if a limit is reached.
