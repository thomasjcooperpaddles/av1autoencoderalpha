This is a tool designed to use FFMPEG to convert all various media formats into AV1 format, both 1080p and 4K.

Current release: **V0.309** (2026-11-14). Full history in CHANGELOG.md; every setting is explained in AV1_Pipeline_instructions.txt.

It will detect the format, frames, cropping, and all aspects of the input video, then calibrate itself to only render active lines.

It will upscale anything below 1080 lines to 1080 with an AI upscaler (Real-ESRGAN, run as a TensorRT engine when TensorRT is installed). An HDR source below 1080 lines keeps its own size instead, since the AI upscaler works on SDR only.

It will pass through footage already 1080p.

It will pass through anything above 1080 lines at its own size (4K stays 4K, a scope film keeps its lines); only a picture taller than 2160 lines comes down to 2160. Set target_res = 1080 (or 720, 480) to bring everything to that height instead. The "Cap at target" box makes the target a hard ceiling for files that are already AV1 as well.

A file that is already AV1 at full height keeps its picture untouched; its audio, subtitles, name and tags are still done.

HDR sources keep their own HDR (HDR10, Dolby Vision as HDR10, HLG as PQ). SDR stays SDR.

It will keep files from growing: a file that is not AI upscaled may not come out bigger than its source, and an AI upscale at most +50% (+100% for 720p sources), each with a 10% tolerance. Only the picture is measured; audio is not counted. An encode heading past its cap is stopped early and re-encoded tighter rather than finished and thrown away.

It will pull metadata, and create an info sidecar. The file and folder names decide which film it is; TMDB and a check of the first ten minutes' frames confirm it where they can.

It will sort audio tracks to only English and Japanese (for anime), putting English first. Track 1 is a dialogue-boosted English stereo track; track 2 is the original English master, copied untouched; track 3 is the Japanese original.

It will generate subtitles in both English and translated to Japanese automagically.

Animation is detected per film and gets a light sharpen to undo upscale blur; live action is never sharpened.

It keeps a log of every finished film (films_processed.csv in the output folder), sets aside a lower-quality duplicate of a film it has already finished, and moves a source to a "faulted" folder when its finished picture fails the checks.

Only one GPU job runs at a time (encode, upscale, transcription or frame check); the next film's CPU work is prepared alongside it.

Still very much in alpha.
Designed for RTX 40/50 series NVIDIA GPUs (AV1 encoding on the GPU), with CUDA. An RTX 30 or older card falls back to the CPU encoder.

**Install:** Windows - run AV1PipelineSetup.exe. macOS - AV1PipelineSetup-macOS.command (see unix/README_macOS.md).
After installing, put your own TMDB API key in av1_pipeline_config.txt (tmdb_api_key =) if you want films named and tagged automatically.

Enjoy.
