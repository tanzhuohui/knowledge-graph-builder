"""Schema 路径解析：本地 schema.json 缺失时回退到版本化的示例模板。"""

import os


def resolve_schema_path(schema_path=None):
    """返回可读取的 schema 路径。

    默认使用 config/schema.json（本地演化、不纳入 Git）；首次运行或新克隆中
    该文件不存在时，回退到同目录的 schema.example.json。显式传入的路径若
    两者都不存在，则原样返回，让调用方在读取时得到明确的 FileNotFoundError。
    """
    if schema_path is None:
        schema_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "config", "schema.json"
        )
    if os.path.exists(schema_path):
        return schema_path
    example_path = os.path.join(os.path.dirname(schema_path), "schema.example.json")
    if os.path.exists(example_path):
        return example_path
    return schema_path
