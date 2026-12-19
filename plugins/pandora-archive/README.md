# pandora-archive

Hermes 侧会话归档入口：`session_archive` 调 Metis `archive`（M-07，caller hermes）。

- `session_id`：会话标识；缺省由本插件生成 UUID。
- `turns` / `text`：会话原文（turns 为 `[{role, content}]` 数组，Metis 拼成「用户/助手」Markdown）。
- `sink_templates`：`decisions` / `people` / `methods` / `topics` 子集，非空时归档后触发 Z-19 note.sink。

Metis 归档端口把原文写 Rhea R-05（owner_system=metis，doc_kind=conversation），并向 Mnemos 发 Mn-20 写记忆。
