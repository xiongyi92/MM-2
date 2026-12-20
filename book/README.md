# 云原生私有云平台工程实践

**副标题：** OpenStack、Kubernetes、Prometheus 与 CloudOps

**编著：** MM-2 CloudOps 项目组

**版本：** 2026 年 12 月 · 黑白印刷版

**篇幅：** 8 篇 50 章，正文约 51.2 万中文字符，配套 12 幅黑白矢量插图及大量表格、代码与配置示例

**成品：** [dist/云原生私有云平台工程实践-黑白印刷版.pdf](dist/云原生私有云平台工程实践-黑白印刷版.pdf)，A4 黑白印刷版，367 页，含封面、前言、详细目录、8 篇篇章页、50 章正文、两篇附录与 63 个 PDF 书签

## 内容简介

本书以 MM-2 一体化私有云实验平台为真实案例，系统讲解 OpenStack、Kubernetes、Prometheus、Grafana、Alertmanager 与 CloudOps 云管平台所涉及的组件技术、工作原理和工程应用。全书按照“基础环境—I 层基础设施—P 层容器平台—可观测性体系—CloudOps 后端—CloudOps 前端—平台治理—综合实战”的顺序展开，既剖析 KVM/QEMU、libvirt、Neutron/OVS、Nova/Placement、kubeadm、Flannel、CoreDNS、PromQL、RBAC、双后端存储、事件持久化、服务自动发现与流水线引擎等关键机制，也给出可复现的部署、配置、排障与验证方法。

本书适合云计算工程师、平台运维工程师、DevOps 工程师、系统架构师以及计算机相关专业高年级学生阅读，可作为私有云与云原生技术课程教材、工程实践手册和项目交付参考书。

## 图书结构

| 篇章 | 章节 | 主题 |
|---|---|---|
| 第一篇 基础与环境 | 第 1–5 章 | 总体架构、实验环境、openEuler/Linux、虚拟化、自动化部署 |
| 第二篇 OpenStack 基础设施层 | 第 6–15 章 | Keystone、Glance、Nova、Placement、Neutron、OVS、Horizon、运维与安全 |
| 第三篇 Kubernetes 容器平台 | 第 16–25 章 | 运行时、kubeadm、工作负载、Service/CoreDNS、Flannel、存储调度、Event、多集群与安全 |
| 第四篇 可观测性体系 | 第 26–31 章 | Prometheus、Exporter、PromQL、Alertmanager、Grafana、日志与采样 |
| 第五篇 CloudOps 后端架构 | 第 32–40 章 | HTTP 路由、认证 RBAC、双存储、客户端封装、Agent、监控、服务订阅、应用商店、流水线 |
| 第六篇 CloudOps 前端与交互 | 第 41–45 章 | Vue 3 + Vite、路由组件、可视化、主题国际化、页面体验 |
| 第七篇 平台治理与运维 | 第 46–49 章 | 多租户、通知审计、配置中心、容量可靠性与安全治理 |
| 第八篇 综合实践与展望 | 第 50 章 | 端到端实战、故障案例库、演进路线 |

## 目录与阅读路线

- 全书详细目录见 [OUTLINE.md](OUTLINE.md) 与 [目录.md](目录.md)。
- 前置内容见 [00-前言与阅读指南.md](00-前言与阅读指南.md)。
- 正文位于 `chapters/`，按 `01-…md` 至 `50-…md` 编号。
- 黑白插图位于 `figures/`，由图脚本 [gen_figures.py](gen_figures.py) 生成。
- 附录见 [99-附录A-术语表.md](99-附录A-术语表.md) 与 [99-附录B-参考文献.md](99-附录B-参考文献.md)。

## 打印与构建

本书采用 Markdown 单一源文件管理，使用 [build_book.py](build_book.py) 完成字数统计、目录生成、HTML 排版与黑白打印样式注入，并调用本机 Chrome/Edge 无头模式输出 A4 PDF。构建方式：

```bash
python book/build_book.py --check      # 校验篇章节数、字数与图片引用
python book/build_book.py --html       # 生成 book/dist/book-print.html
python book/build_book.py --pdf        # 生成 book/dist/云原生私有云平台工程实践-黑白印刷版.pdf
```

打印样式采用 9.5pt 正文、A4 纸张、黑白灰配色、章节另起新页、表格与代码块避免跨页断裂，适合黑白激光打印与胶装成书。

## 目录结构

```text
book/
├── README.md
├── OUTLINE.md                 # 8 篇 50 章规划与插图映射
├── STYLE_GUIDE.md             # 统一写作规范
├── 00-前言与阅读指南.md
├── 目录.md                    # 生成的详细目录
├── 99-附录A-术语表.md
├── 99-附录B-参考文献.md
├── chapters/                  # 50 章正文
├── figures/                   # 12 幅黑白 SVG 插图
├── gen_figures.py             # 插图生成脚本
├── build_book.py              # 校验、HTML 与 PDF 构建脚本
└── dist/                      # 构建产物（PDF 入库，HTML 为临时文件）
```
