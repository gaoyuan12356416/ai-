# YouTube 全局素材池历史准备失败

只有同一租户、同一素材 ID 后续在全局池绑定的任务有匹配的公开回执时，才从异常列表及计数中排除旧的未绑定准备失败行。仅有排期、上传中或结果未知的记录不能消除历史异常。重新分配不要求沿用旧频道或文件指纹。不同素材的同剧记录互不影响。

“全部”中保留原记录并标为已解决，实际成功任务只计一次。查询使用同一事务，按完整队列判断后分页，不改写数据库、回执、调度或重试权限。

在数据盘 source 目录检出核对过的 GitHub 提交，运行 `python3 ops/youtube-global-resolved-20261218/deploy.py check` 与 `python3 ops/youtube-global-resolved-20261218/deploy.py apply`。仅切换主 API。检查上级目录 backup 中的 manifest、调度状态和原 YouTube worker 进程。回退时在原提交下执行 `python3 ops/youtube-global-resolved-20261218/deploy.py rollback`，保留现有业务数据。
