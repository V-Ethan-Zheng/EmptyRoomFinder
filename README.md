# EmptyRoomFinder（SQLite + Python 本地版）

基于 **SQLite 本地数据库** 与 **Python 标准库**（零第三方依赖）实现的空教室查询工具，支持网页查询、局域网手机访问、命令行查询、多格式课表导入，以及动态导出单文件离线 HTML。

## 目录结构

```text
EmptyRoomFinder/
├── .gitignore
├── LICENSE                           # MIT 开源协议
├── app.py                            # 统一命令行入口（serve / init / query / export）
├── empty_room_finder/
│   ├── __init__.py                   # 默认路径配置
│   ├── db.py                         # SQLite 表结构与空教室查询逻辑
│   ├── importer.py                   # 支持 HTML 快照 / JSON / CSV 解析与事务入库
│   ├── exporter.py                   # 从 SQLite 动态生成单文件离线 HTML
│   └── server.py                     # ThreadingHTTPServer 后端 API 与静态资源服务
├── samples/
│   ├── default_schedule.json         # 脱敏的 2 周示例课表（首次运行自动导入）
│   └── sample_import.csv             # CSV 导入格式示例文件
├── web/                              # 在线版前端页面（index.html / style.css / app.js）
├── sources/                          # 自定义课表数据源目录
├── data/                             # 运行期自动生成的 SQLite 数据库目录
└── tests/
    └── test_empty_room_finder.py     # unittest 自动化测试
```

## 快速开始

### 1. 启动本地 Web 服务

```powershell
python app.py serve --port 8000 --open
```

- 首次运行会自动从 `samples/default_schedule.json` 初始化 `data/empty_rooms.db`。
- 浏览器访问 `http://127.0.0.1:8000/` 即可使用。
- 默认绑定 `0.0.0.0`，同一局域网下的手机可通过控制台或页面「课表数据」弹窗中的局域网地址访问（优先展示 RFC1918 私网 `192.168.*` / `10.*` / `172.16-31.*` 地址）。
- 安全默认：为防止局域网未授权刷新，`POST /api/reload` 默认仅允许本机回环地址（`127.0.0.1` / `::1`）调用；如确需允许局域网设备触发重载，可显式传入 `--allow-lan-reload`。

### 2. 命令行直接查询空教室

按日期与时间查询：

```powershell
python app.py query --date 2026-09-07 --start 14:00 --end 15:35
```

按教学周、星期与节次查询（并显示有课教室）：

```powershell
python app.py query --week 1 --weekday 1 --first-period 5 --last-period 6 --show-occupied
```

### 3. 更新课表数据

将新的课表文件放入 `sources/` 目录（支持 `.html` 离线快照、`.json`、`.csv`），然后：
- 在网页右上角点击 **课表数据 → 重新读取课表**；或
- 在命令行运行：

```powershell
python app.py init
```

也可以直接体验内置 CSV 示例或显式指定单个/多个文件导入：

```powershell
python app.py init --source .\samples\sample_import.csv
```

> **重要说明（全量替换语义）**：`sources/` 目录一旦非空，就会**全量替换**默认示例课表并重建数据库，而不是在默认数据上增量叠加。若希望保留基础课表并追加新课表，请将基础课表也放入 `sources/`，或通过多个 `--source` 参数一并传入。若本轮导入仅包含纯 CSV 或无 `meta` 字段的 JSON，系统会根据新导入数据的实际日期范围自动计算 `start_date`、`end_date` 和 `weeks`。

#### CSV 格式说明（UTF-8）

```csv
date,room_number,start,end,room_name
2026-09-07,A201,08:00,09:35,教学楼A 201 阶梯教室
```

#### JSON 格式说明

支持与离线快照同构的 `{ "meta": ..., "rooms": [...], "days": { ... } }`，也支持扁平列表格式：

```json
{
  "schedules": [
    {
      "date": "2026-09-07",
      "room_number": "A201",
      "room_name": "教学楼A 201 阶梯教室",
      "start": "08:00",
      "end": "09:35"
    }
  ]
}
```

### 4. 导出单文件离线快照

```powershell
python app.py export --output data/EmptyRoomFinder-offline.html
```

或在网页「课表数据」弹窗中点击 **下载手机离线页**。

## 运行测试

```powershell
python -m unittest discover -s tests -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
