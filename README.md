This is a tool designed to use FFMPEG to convert all various media formats into AV1 format, both 1080p and 4K.

Current release: **V0.298** (2026-10-28). Full history in CHANGELOG.md; every setting is explained in AV1_Pipeline_instructions.txt.

It will detect the format, frames, cropping, and all aspects of the input video, then calibrate itself to only render active lines.

It will upscale anything below 1080 lines to 1080 with an AI upscaler (Real-ESRGAN, run as a TensorRT engine when TensorRT is installed).

It will pass through footage already 1080p.

It will pass through anything above 1080 lines at its own size (4K stays 4K, a scope film keeps its lines); only a picture taller than 2160 lines comes down to 2160. Set target_res = 1080 to bring everything to 1080 instead.

HDR sources keep their own HDR (HDR10, Dolby Vision as HDR10, HLG as PQ). SDR stays SDR.

It will keep every file to a size cap: at most +50% of the source, +100% for 720p sources.

It will pull metadata, and create an info sidecar.

It will sort audio tracks to only English and Japanese (for anime), putting English first. Track 1 is a dialogue-boosted English stereo track; track 2 is the original English master, copied untouched; track 3 is the Japanese original.

It will generate subtitles in both English and translated to Japanese automagically.

Animation is detected per film and gets a light sharpen to undo upscale blur; live action is never sharpened.

Still very much in alpha.
Designed for RTX 40/50 series NVIDIA GPUs (AV1 encoding on the GPU), with CUDA. An RTX 30 or older card falls back to the CPU encoder.

**Install:** Windows - run AV1PipelineSetup.exe. macOS - AV1PipelineSetup-macOS.command (see unix/README_macOS.md).
After installing, put your own TMDB API key in av1_pipeline_config.txt (tmdb_api_key =) if you want films named and tagged automatically.

Enjoy.
