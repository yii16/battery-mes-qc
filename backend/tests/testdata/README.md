# 测试身份数据

`identities_000007.json` 是 18 条基准曲线使用的身份输入（2 条）：

- 电芯：`FC-BATCH-DEMO-001-000007`
- 批次：`BATCH-DEMO-001`
- `bind_id=400114` / FORMATION
- `bind_id=400149` / GRADING

文件不含 `model_id`，复现时需指定 `--model-id MODEL-LFP-280A`。
复现前需确保该型号的 FORMATION/GRADING v3 模板已启用
（`scripts/generate_templates.py --apply`）。

```powershell
cd D:\Adatabase\battery-mes-qc
$env:PYTHONPATH = "$PWD\backend"

# 先 dry-run 确认
.\.venv\Scripts\python.exe scripts\generate_curves.py `
    --identities backend\tests\testdata\identities_000007.json `
    --model-id MODEL-LFP-280A

# 确认后写入（幂等；已有曲线会跳过）
.\.venv\Scripts\python.exe scripts\generate_curves.py `
    --identities backend\tests\testdata\identities_000007.json `
    --model-id MODEL-LFP-280A --apply
```

该文件只用于测试/复现，不包含密钥；不要写入其他环境或修改其中的
`cell_code` / `bind_id`。
