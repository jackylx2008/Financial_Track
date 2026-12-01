"""Financial Track 图形界面入口

用途：
  打开精简 Tk 控制窗，通过本地 HTML 工作台运行安卓流水采集、邮件/PDF 处理、交易归一、
  账本构建、审核导出、资金池汇总、订单归档和 AI 服务自检工作流。

配置文件：
  固定读取项目根目录 ``config.yaml``；本机路径、邮箱授权码和模型路径由被 Git 忽略的
  ``common.env`` 提供，附件密码保存在专用本地 env 文件中。

必填参数：
  无。各工作流参数在 HTML 工作台对应页面填写。

示例：
  python main.py

输出：
  Tk 控制窗负责启动和退出本地服务；HTML 工作台显示实时日志、总体进度、状态与实际耗时；各工作流仍写入其原有 ``raw_data/``、
  ``processed_data/`` 和 ``logs/`` 目标位置。
"""

from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent

from flows.gui.app import run


if __name__ == "__main__":
    raise SystemExit(run(PROJECT_ROOT))
