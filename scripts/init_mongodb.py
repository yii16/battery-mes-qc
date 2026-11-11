"""MongoDB 初始化脚本（幂等）。

用法（项目根目录）：
    .venv/Scripts/python.exe scripts/init_mongodb.py

会做三件事：
1. 测试 Atlas 连接；
2. 创建/修正 cell_step_curves、process_templates、curve_ref_outbox 索引；
3. 打印当前索引清单。

注意：脚本会删除旧索引 uq_cell_process_step（唯一键缺少 bind_id，
会阻止同一电芯复测产生新曲线），索引定义以 app/db/indexes.py 为准。
"""

import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")

from app.config import settings  # noqa: E402
from app.db.indexes import index_names, ensure_indexes  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402


def main() -> int:
    status = mongodb.check_connection()
    print("MongoDB 连接：", status)

    if status.get("status") != "connected":
        print("\n连接失败，请检查 backend/.env 中的 MONGODB_URI 与网络。")
        return 1

    db = mongodb.get_database()

    print("\n执行索引同步：")
    for action in ensure_indexes(db):
        print("  [%(action)s] %(collection)s.%(index)s" % action)

    print("\n数据库：", settings.MONGODB_DATABASE)
    print("集合：", sorted(db.list_collection_names()))

    print("\n当前索引：")
    for collection, names in index_names(db).items():
        print("  %s: %s" % (collection, ", ".join(names)))

    mongodb.close()
    print("\nMongoDB 初始化完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
