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
| AIFF, WAV, MP3, FLAC, OGG, M4A, MP4, MOV, WebM | FFmpeg and `faster-whisper==1.2.1` in the server's Python environment | Transcript of English speech |

Preload the `Systran/faster-whisper-tiny.en` model and tokenizer in the host user's
default Hugging Face cache before transcribing. Extraction runs offline on CPU.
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

A batch allows 64 records, 16 MiB per media file and 64 MiB total, with 1 MiB
each for the manifest and extracted JSON. Each prompt needs 1–4,000 characters
and each label allows up to 1,000. Use images up to 16 megapixels and recordings
up to six minutes. A decoder has 45 seconds and a batch has two minutes.
Split the batch if a limit is reached.
