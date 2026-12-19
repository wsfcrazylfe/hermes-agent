# pandora-knowledge

Pandora Clio 知识系统薄插件。以 `caller=Hermes` 只读接入 Clio RPC（默认 `http://127.0.0.1:19010/rpc`），
暴露 toolset `pandora_knowledge`：knowledge_search / knowledge_page / browse_knowledge / kb_search / kb_doc_list / kb_doc_get。
环境变量：PANDORA_CLIO_ENDPOINT（可选）、PANDORA_OWNER（缺省 hermes）。
