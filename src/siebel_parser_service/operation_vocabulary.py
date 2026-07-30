"""Versioned semantic operation vocabulary shared with requirement IR extraction."""

OPERATION_VOCABULARY_VERSION = "1.0.0"

_OPERATIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("RESOLVE_BUSINESS_SERVICE", "解析并取得 Business Service", ("BS",)),
    ("RESOLVE_BUSINESS_OBJECT", "解析并取得 Business Object", ("BO",)),
    ("RESOLVE_BUSINESS_COMPONENT", "解析并取得 Business Component", ("BC",)),
    ("CREATE_PROPERTY_SET", "创建 Property Set", ("PROPERTY_SET",)),
    ("RUN_WORKFLOW", "启动 Workflow Process", ("WORKFLOW",)),
    ("INVOKE_BUSINESS_SERVICE", "调用 Business Service 方法", ("BS",)),
    ("INVOKE_BUSINESS_COMPONENT_METHOD", "调用 Business Component 方法", ("BC",)),
    ("RAISE_BUSINESS_ERROR", "抛出 Siebel 业务错误", ("APPLICATION",)),
    ("READ_PROPERTY", "读取 Property Set 属性", ("PROPERTY_SET",)),
    ("WRITE_PROPERTY", "写入 Property Set 属性", ("PROPERTY_SET",)),
    ("PREPARE_QUERY", "清理并准备 BC 查询", ("BC",)),
    ("SET_SEARCH_SPEC", "设置 BC 字段查询条件", ("BC",)),
    ("SET_SEARCH_EXPRESSION", "设置 BC 查询表达式", ("BC",)),
    ("QUERY_BUSINESS_COMPONENT", "执行 BC 查询", ("BC",)),
    ("NAVIGATE_FIRST_RECORD", "定位 BC 第一条记录", ("BC",)),
    ("NAVIGATE_NEXT_RECORD", "定位 BC 下一条记录", ("BC",)),
    ("INSERT_BUSINESS_COMPONENT", "创建 BC 记录", ("BC",)),
    ("WRITE_FIELD", "写入 BC 字段", ("BC",)),
    ("PERSIST_BUSINESS_COMPONENT", "提交 BC 记录", ("BC",)),
    ("DELETE_BUSINESS_COMPONENT", "删除 BC 记录", ("BC",)),
    ("READ_FIELD", "读取 BC 字段", ("BC",)),
    ("ACTIVATE_FIELD", "激活 BC 字段", ("BC",)),
)


def operation_vocabulary(ir_schema_version: str) -> dict[str, object]:
    return {
        "vocabulary_version": OPERATION_VOCABULARY_VERSION,
        "ir_schema_version": ir_schema_version,
        "operations": [
            {
                "code": code,
                "description": description,
                "target_types": list(target_types),
            }
            for code, description, target_types in _OPERATIONS
        ],
    }
