"""战斗状态条与换人读数。输入已标准化的同一战斗帧，不发键鼠也不记录姓名。"""
from functools import lru_cache
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import vision


# 1080p 轮盘的四个头像位置固定。进本和换人实测只有当前操作的角色没有数字。
BADGES=((183,829),(107,938),(210,1012),(284,910))
# 143 张实机小图里有 22 张处于轮盘整体右移的动画帧。四像素平移覆盖这批键帽的中心偏差。
SHIFTED_BADGES=tuple((x+4,y) for x,y in BADGES)


@lru_cache(maxsize=1)
def digits():
    """由系统衬线体绘制 1 至 4 的四张小字形，只缓存数字，不复制游戏头像。"""
    try:
        font=ImageFont.truetype("cambriab.ttf",18)
    except OSError:
        font=ImageFont.truetype("timesbd.ttf",18)
    bank=[]
    for i in range(1,5):
        tile=Image.new("L",(25,25),27)
        ImageDraw.Draw(tile).text((12,12),str(i),fill=185,font=font,anchor="mm")
        # 约 13 像素高的数字，留两行边距并模仿抗锯齿，容许两像素上下浮动。
        bank.append(cv2.GaussianBlur(np.asarray(tile)[5:21,6:19],(3,3),.65))
    return tuple(bank)


def badge(frame,x,y):
    """读取黑底浅金数字，分数接近时保持未知。只处理给定键帽周围 19×20 像素。"""
    patch=cv2.cvtColor(frame[y-10:y+10,x-9:x+10],cv2.COLOR_BGR2GRAY)
    if np.count_nonzero(patch<64)<65 or patch.std()<18:
        return None
    matches=[float(cv2.matchTemplate(patch,g,cv2.TM_CCOEFF_NORMED).max()) for g in digits()]
    ordered=np.argsort(matches)
    first,second=ordered[-1],ordered[-2]
    # 两帧实拍三键分数 0.78 至 0.85，最相似的 1 / 4 差约 0.08。
    return int(first)+1 if matches[first]>.66 and matches[first]-matches[second]>.045 else None


def active(frame):
    """根据三枚对应各自槽位的候补序号定位无键帽的在场头像。动画、错号和多处缺失都返回未知。"""
    # 先读原位置；失败后只允许整套框一起移动，严禁拼凑两个位置各自缺失的序号。
    return _wheel(frame,BADGES,allow_dim=True) or _wheel(frame,SHIFTED_BADGES,allow_dim=False)


def _wheel(frame,centers,*,allow_dim):
    """在一套固定键帽坐标确认在场槽号。仅常规位置允许一个有扫光的弱字形，平移复核要求三枚都清楚。"""
    # 实拍在场头像边缘暗像素 0 至 4，黑底键帽 128 至 186。亮部和暗部之间保留拒判区。
    counts=[int(np.count_nonzero(frame[y-8:y+8,x-7:x+7].min(2)<67)) for x,y in centers]
    bright=[i for i,k in enumerate(counts) if k<38]
    if len(bright)!=1 or sum(k>90 for k in counts)!=3:
        return None
    good=0
    for i,(x,y) in enumerate(centers):
        if i==bright[0]:
            continue
        number=badge(frame,x,y)
        if number==i+1:
            good+=1
        elif number is not None or not allow_dim:
            return None
        else:
            # 冷却扫光可能压低一个数字。只补认本槽对应的字形，另两枚序号仍须独立匹配。
            gray=cv2.cvtColor(frame[y-10:y+10,x-9:x+10],cv2.COLOR_BGR2GRAY)
            if cv2.matchTemplate(gray,digits()[i],cv2.TM_CCOEFF_NORMED).max()<.49:
                return None
    return bright[0]+1 if good>=2 else None


def _progress(frame,top,bottom,left,right,*,cutoff,margin,gap):
    """由连续亮列和上缘反差测条长。容许少量文字缝隙，拒绝整屏闪白与散乱片段。"""
    roi=frame[top:bottom,left:right].min(2)
    above=frame[top-margin:top-margin+2,left:right].min(2).mean(0)
    ink=(roi>=cutoff).sum(0)>=(bottom-top)//2
    # 既要亮，也要位于实际横条而非过曝背景中。条内文字允许遮住最多 gap 像素。
    ink &= (roi.mean(0)-above)>25
    joined=cv2.morphologyEx(ink.astype(np.uint8)[None,:],cv2.MORPH_CLOSE,np.ones((1,gap),np.uint8))[0]
    dark=np.flatnonzero(joined==0)
    run=int(dark[0]) if dark.size else len(joined)
    if run<5 or ink[:run].mean()<.64 or ink[run:].sum()>max(38,len(ink)*.14):
        return None
    return run/len(joined)


def player_hp(frame):
    """按实拍下方白色血条估算当前角色生命比例。单帧结果只供判定，紧急动作需要连续确认。"""
    # 金色表示盾的覆盖，不能将金色长度作为生命值。由调用者补读当前值与上限。
    samples=frame[1002:1010,793:1126]
    if np.count_nonzero((samples[:,:,2]>186)&(cv2.subtract(samples[:,:,2],samples[:,:,0])>48))>72:
        return None
    return _progress(frame,1001,1011,788,1132,cutoff=134,margin=6,gap=13)


def numbers(frame):
    """只识别生命条正中的两块数字。分数、格式、范围或两次裁切结果不一致均返回空。"""
    pieces=[frame[993:1017,910:1013],frame[994:1018,916:1005]]
    if pieces[0].std()<15:
        return None
    values,_=vision.reader().text_recognizer(pieces)
    if len(values)!=2 or min(v for _,v in values)<.69:
        return None
    texts={"".join(s.split()).replace("／","/") for s,_ in values}
    if len(texts)==1 and (match:=re.fullmatch(r"(\d{1,6})/([1-9]\d{1,5})",texts.pop())):
        now,total=map(int,match.groups())
        if now<=total:
            return now/total
    return None


def stagger(frame):
    """按上方敌人血条下的细条读取累积量。无信号不等于击破，绝不据此宣布获得胜利。"""
    return _progress(frame,94,98,681,1239,cutoff=135,margin=5,gap=7)


def full(frame):
    """判断血条上方的横向技能资源是否接近全亮。只作为长按候选条件，不虚构具体针剂数。"""
    value=_progress(frame,980,986,799,1121,cutoff=128,margin=6,gap=7)
    return value is not None and value>=.985


def injecting(frame):
    """识别法索治疗中的青色过渡。它只延长一次观察时间，永远不作为消耗成功的证据。"""
    # 10:54 实测青光完整展开时为 273 至 276 列，初起时仅 25 至 113 列。
    band=frame[980:987,813:1121].astype(np.int16)
    blue,green,red=cv2.split(band)
    teal=(green>155)&(green-red>22)&(blue>165)
    return bool(np.count_nonzero(teal.sum(0)>=4)>=200)


def injector_level(frame):
    """读法索针剂已填比例。未辨认出量槽时返回未知，不能用闪光或 HUD 消失代替资源消耗。"""
    # 法索换入后槽宽约 308，未满六支时转成暗红。六支刻度位于三分之一处。
    band=frame[980:987,813:1121].astype(np.int16)
    red=(band[:,:,2]>125)&(band[:,:,2]-band[:,:,1]>48)&(band[:,:,2]-band[:,:,0]>16)
    filled=red.sum(0)>=3
    if filled.mean()>=.98:
        return float(filled.mean())
    # 实拍消耗后首帧是青色闪光。后续先出现刻度（约 62 至 70 个红像素），
    # 再显示从左向右恢复的暗红针剂。两项都验证，避免将灰屏识别为零支。
    mark=frame[974:995,910:925].astype(np.int16)
    if np.count_nonzero((mark[:,:,2]-mark[:,:,1]>35)&(mark[:,:,2]>175))<40:
        return None
    if np.count_nonzero(band.min(2)<90)<1200:
        return None
    # 刻度本身会贡献几个零散红点。只计从左端开始的连续色带，其他位置容许不超过 12 列。
    joined=cv2.morphologyEx(filled.astype(np.uint8)[None,:],cv2.MORPH_CLOSE,np.ones((1,5),np.uint8))[0]
    run=int(np.flatnonzero(np.r_[joined,0]==0)[0])
    if filled[run:].sum()>12 or (run>10 and filled[:run].mean()<.85):
        return None
    return run/len(filled)


def injectors_ready(frame):
    """判断法索针剂是否攒满。实机信号为满粉条和独立的 HOLD 字样，不能把技能高亮当满针。"""
    # 本机满槽的 308 列为 BGR 约 (121,55,223)，余量 96% 时提示仍未出现。
    # 青色消耗闪光的蓝绿通道更亮，白字、橙条和短技能阈值都不符合这组颜色。
    band=frame[980:987,813:1121].astype(np.int16)
    pink=(band[:,:,2]>145)&(band[:,:,2]-band[:,:,1]>55)&(band[:,:,2]-band[:,:,0]>18)
    if np.count_nonzero(pink.sum(0)>=3)<304:
        return False
    # HOLD 在横条右侧 E 键上方，本机两种独立框的分数为 0.69 至 0.80。仅在接近满槽时读字。
    if (frame[961:974,1182:1218].min(2)>172).sum()<24:
        return False
    words,_=vision.reader().text_recognizer([frame[955:975,1177:1224],frame[959:976,1177:1223]])
    return len(words)==2 and all(word.strip().upper()=="HOLD" and score>=.65 for word,score in words)
