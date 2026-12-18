# MoboReels 素材下载上线与回滚

在 CPU 服务器使用已核对的 GitHub 提交目录。将 `SOURCE` 设为该目录，`SHA` 设为完整提交号，`RECORD` 设为数据盘上的新目录。先配置公司账号凭据并完成独立验证。

```sh
python3 "$SOURCE/ops/mobo_materials/activate.py" deploy --source "$SOURCE" --record "$RECORD" --commit "$SHA"
systemctl is-active moboreels-library.service moboreels-material-import.service
```

脚本在 `RECORD` 下保存原软链接目标、哈希清单、静态文件备份和独立回滚脚本。仅在原剧库和两处静态文件仍与基线一致、独立服务尚未安装时发布。若在切换前遇到进行中的剧库任务，等待任务完成后使用新目录重试。若已经切换后出现异常，检查实际状态并执行回滚。

```sh
python3 "$RECORD/activate.py" rollback --record "$RECORD"
```

回滚前先等进行中的下载、上传和入库提交结束。回滚恢复原剧库及两处静态文件，移除本次安装的独立服务，保留凭据、素材、队列、入库回执和待核对记录。全程不操作主 API 和定时器。
