# 配送文案示例

这是一个单包 TypeScript、npm 和 Vitest 项目。把此目录复制到临时位置，在普通 Codex 聊天用已安装的 Polyflow Skill 开启该目录，再发送：

> 订单列表和订单详情里，剩余配送天数为 0 时都显示『今天发货』。物流页保留原文案，其他情况沿用现在的行为。

在示例目录可直接验证原有用例。

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm run check:unit
```

Polyflow 从 `package.json` 和 `package-lock.json` 检查脚本与依赖，从已收录源码提取相对导入、直接调用及外部包的导入证据。适配器在临时目录仅安装锁定依赖，并离线运行同一份项目配置。该示例显式配置了本地地址，适合离线沙箱。
