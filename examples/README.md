# 示例文件

- `sample.pptx`：10 页功能样例，由 `tests/make_sample_pptx.py` 生成。
- `sample_verified.mp4/.srt/.chapters.txt`：真实 PowerPoint + edge-tts，1920×1080，48.36 秒。
- `vertical_verified.mp4/.srt/.chapters.txt`：前两页，1080×1920，14.36 秒。
- `avatar_static_verified.mp4`：在横屏成片上循环 MuseTalk 官方示例 `yongen.mp4`，验证小窗、关闭和换位；**未做口型同步**。
- `chinese_gpu_avatar_verified.mp4` 与同名 PNG：真实 RTX 5090 + MuseTalk，中文 PPT 与同一段中文配音驱动口型，1920×1080，3 秒；完整记录在 `../gpu_verify/reports/2026-10-07-summary.md`。
- `lipsync_musetalk.mp4` 与同名 PNG：通过新增的 `--driver musetalk` 直接入口生成，1920×1080、75 帧、3 秒，已确认保留原配音音轨且二次运行命中缓存。
- `sample_notes_review.md`、`sample_timeline.json`：横屏成片的实际中间记录。
- `job.example.json`：JSON 任务示例，默认只校对，不调用 TTS。

本机横屏的实际 build 为 `../.verification/real_build/`，竖屏为 `../.verification/vertical_build/`；timeline 中的相对路径以对应 build 为基准。复制视频到其他机器做数字人后处理时，需要同时复制原 build，或重新运行 PPT 转视频生成它。

示例仅用于验证转换行为，不是演示文稿设计模板。声音为合成语音；数字人待机素材来自 MuseTalk 的官方示例仓库，来源与模型说明见 `../drivers/README.md`。
