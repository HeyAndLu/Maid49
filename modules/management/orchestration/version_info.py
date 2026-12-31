"""公开版本、Windows 文件版本和下载附件名。启动界面与发行检查共用同一份常量。"""

# 正式版把 BETA 设为 None；数字按十进制比较，不以 Windows 的第四段判定稳定性。
CORE=(0,8,0)
BETA=12
BASE=".".join(map(str,CORE))
PRODUCT=BASE+(f"-beta.{BETA}" if BETA is not None else "")
TAG="v"+PRODUCT
WINDOWS=BASE+"."+str(BETA or 0)
PLAYER=f"Maid49-{TAG}-Windows-x64.zip"
SOURCE=f"Maid49-{TAG}-Source.zip"
