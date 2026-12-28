# 🚲 迪卡侬公路车跨平台比价监控（本地看板 + 0元云端推送手机）

支持 **本地可视化看板** + **GitHub Actions 免费云端 24 小时监控（电脑关机照常推手机）**，默认预置 4 款热门公路车：

- **RC120**（Triban RC 120 铝合金弯把公路车 · 银灰色 · 迪卡侬官方）
- **NCR AF**（Van Rysel NCR AF 公路自行车 · 星耀白 · 迪卡侬官方）
- **EDR AF CUES**（Van Rysel EDR AF CUES 公路车 · 绿松石色 · 迪卡侬官方）
- **EDR AF Claris**（Van Rysel EDR AF Claris · 京东 SKU `100206489143` + SMZDM 全网监控）

---

## 一、方案 A：电脑关机也推手机（GitHub Actions 0 元免费云端监控）

云端每 **2 小时** 自动运行一次：
1. 抓取 **迪卡侬中国官网**（与微信小程序同源标价）的最新售价与尺码库存；
2. 抓取 **什么值得买（SMZDM）** 上这 4 款车的全网最新好价（自动覆盖 **京东 / 天猫 / 淘宝百亿补贴 / 拼多多** 优惠爆料，过滤配件）；
3. 一旦降价、达到目标价，或 SMZDM 出现新好价，立刻推送到你手机微信或 iPhone！

### 3 分钟开启步骤

1. **获取一个免费手机推送 Token**（任选其一）：
   - **PushPlus（最推荐，微信服务号直推）**：打开 https://www.pushplus.plus/ 微信扫码登录，复制你的 `Token`；
   - **Server酱（Turbo）**：打开 https://sct.ftqq.com/ 微信扫码，复制 `SendKey`；
   - **企业微信机器人**：群里添加机器人复制 `Webhook URL`；
   - **Bark（iPhone 强提醒，免微信）**：App Store 装 Bark，复制 `https://api.day.app/你的Key/`。

2. **创建 GitHub 私有仓库并上传代码**：
   - 打开 https://github.com/new 创建一个 **Private（私有）** 仓库（例如 `decathlon-bike-monitor`）；
   - 在本目录执行：
     ```bash
     git init
     git add .
     git commit -m "init bike price monitor"
     git branch -M main
     git remote add origin https://github.com/你的用户名/decathlon-bike-monitor.git
     git push -u origin main
     ```

3. **在 GitHub 仓库里填入推送 Token 并测试运行**：
   - 打开你刚建的 GitHub 仓库 -> **Settings** -> **Secrets and variables** -> **Actions** -> **New repository secret**：
     - 如果用 PushPlus：Name 填 `PUSHPLUS_TOKEN`，Secret 粘贴你的 Token；
     - （可选）Server酱填 `SERVERCHAN_KEY`、企业微信填 `WECOM_WEBHOOK`、Bark 填 `BARK_URL`。
   - 点击仓库顶部的 **Actions** 标签 -> 左侧选 **迪卡侬自行车云端比价监控** -> 点右侧 **Run workflow** 立即测试一次！
   - 约 1 分钟后你手机就会收到 **「🚲 迪卡侬云端比价监控已上线（当前报价汇总）」** 推送，此后即使电脑关机也会每 2 小时自动巡检并推送变价！

> 修改目标价或新增车型：直接在 GitHub 网页编辑 `cloud_config.json` 并保存即可生效。

---

## 二、本地 Web 看板（查折线图 / 登录京东淘宝直抓 / 书签一键同步）

```bash
chmod +x start.sh
./start.sh
```

启动后浏览器自动打开 `http://127.0.0.1:8000`：
- **跨平台比价 & 折线图**：横向对比迪卡侬官方、京东、淘宝、微信小程序券后价；
- **SMZDM 全网好价面板**：按车型筛选京东/天猫/拼多多等全网好价爆料；
- **京东 / 淘宝登录助手**：点击顶部按钮在本机 Chrome 扫码登录一次，即可自动读取京东/淘宝页面价格；
- **书签采集工具**：拖到 Chrome 书签栏，逛电商看到带券到手价点一下即可同步到看板。
