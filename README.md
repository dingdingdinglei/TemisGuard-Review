# 天序明衡 TemisGuard · 公开复核版

投研摘要可能引用了年报里真实存在的金额，却把年度列、单位或合并范围写错。本项目核对断言和原表定位，将修订稿交给独立审核员，再把批准版本与模拟回执绑定。

## 12 月 10 日正式评测

![两组结果](figures/01_results.svg)

同一份贵州茅台 2023 年报、36 对冻结输入、78 次发布工作流调用。受控组独立审批的 15 张模拟回执在原评测中全部通过离线验签。受控组有 14 件拦截、7 件输出校验失败。工具可修 12 件中，4 件首稿正确投递，2 件修订后正确投递。没有真实邮件外发，也没有测量正式批次人工节时。

公开版只展示正式评测汇总。原始模型回包、逐案签名账本与组织者核署资料未公开。下面的测试仅复核本地机制，不能复现云端实验或证明其他年报也会取得相同结果。

## 可运行的离线核验

使用 Python 3.12 或以上版本。在仓库根目录的 PowerShell 中执行以下命令。

~~~powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -B -m pytest -q
~~~

从[巨潮资讯](https://static.cninfo.com.cn/finalpage/2024-03-28/1219429374.PDF#page=161)下载美的集团 2023 年报，原样保存为 midea.pdf 后运行以下命令。

~~~powershell
.venv/Scripts/python.exe -B scripts/check_midea.py midea.pdf
~~~

脚本核对原件指纹、印刷第 160 页的表头与年度列，用 5 个科目在两个年度的 10 个合并金额构造 80 个用例。20 个原值或精确换算用例进入待审，60 个错误用例要求修订。这些用例没有产生投递。网页、云端 API、个人信息、凭据和私有数据库均无需提供。

## 平台与服务分工

![正式评测架构](figures/02_architecture.svg)

## 技术机制

![核查机制](figures/03_controls.svg)

[财报查表](src/assurance_ledger/ict/finance.py) · [精度与 JSON 适配](src/assurance_ledger/ict/draft_v6.py) · [版本与回执](src/assurance_ledger/ict/workflow.py) · [验签](src/assurance_ledger/ict/audit.py) · [测试](tests/test_ict_v6_offline.py)

12 月 12 日新增的离线适配将精确断言与两位小数展示值分开。冲突引用、截断 JSON 和不一致的收件人不会自动通过。此前的正式成绩保持原样。

## 许可与改动

保留上游 LICENSE、NOTICE 及许可说明。本目录仅收录复核所需的 Python 子集、测试和图表，调整了包入口、查表策略、金额与结构化稿件校验，新增美的原表回归。
