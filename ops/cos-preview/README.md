# COS 预览外链

对 AI 桶的对外预览使用绑定的 HTTPS 域名 ads-ai.yingliang.tech。默认域名会强制下载，即使对象已经设为 inline。私有文件需要用预览域名重新签名，不能替换旧 URL 的域名。

已有的 AI 桶样片、私有审片页或报告可在交付主机执行下列命令。参数是已核对的对象键。命令不上传文件，不修改权限。默认 7 天有效，输出 URL 只交付给有权查看的人。其他桶可传对应的 --env-file。file 和 html 仍使用原有的上传配置。

```bash
python3 /root/codex_test/publish_codex_artifact.py preview "$object_key" --expires 604800
```

Python 调用使用 `preview_url(env, key, expires=604800)`。通过 `cos_url(env, key)` 生成的 AI 桶公开链接也使用上述绑定域名。不得把旧签名写入新链接。预览权限、COS 文件上传、内部 GPU 传输和用户主动下载互相独立。

部署时把 features/ai_video_editing/cos_browser.py 同步放到 /root/codex_test/ 以及编辑器的 ai_video_editing 模块目录。仅第一处由交付工具直接加载。先备份旧版并在独立目录测试。

交付前检查实际 GET 的状态、Content-Type 和 Content-Disposition。视频须能在浏览器中直接播放及拖动，带 Range 请求返回 206。含 x-cos-force-download 或 attachment 的链接只能标作下载。私有对象去掉签名后仍应拒绝访问。只记录状态和域名，不记录完整签名。