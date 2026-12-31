"""红藤秘弈桌边服务图鉴。将可读攻略与商品判别特征分开保存，运行时不联网。"""
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import re
import unicodedata

import cv2
import numpy as np

from . import gambit_guide


# 数量、名称、稀有度及基础价核对 https://silverpalace.life/zh-hans/database/scarlet-gambit/
# 检索词按识别用途整理，溢流的效果来自第二包厢第七店实机。
# 初衷之冠和博爱按 https://silverpalace.life/zh-hans/database/items/informant/ 的名柬补齐。
# 后 3 列为图标的低频签名、相邻亮度比较、色相桶。
# 不保存原图或可点击的游戏画面，视觉签名只辅助同名判别，不能代替币种和价格。
_ROWS=(
    ("霜雪之冠",5,"普通","雪花 +3可信度",0xab6cb5a4c41ce6d8a3aa,0x001030d4d4cc7000,-1),
    ("血蔷之冠",5,"普通","蔷薇 +3可信度",0xa97895a0de1de4dda708,0x001030d4d4d47000,11),
    ("金月之冠",5,"普通","月牙 +3可信度",0x252cb4a4f69cb644f366,0x0028f0ccd4d47000,1),
    ("长风之冠",5,"普通","羽毛 +3可信度",0x236cb7a4ce1ce47db320,0x001030d4d4ccf000,-1),
    ("双子之冠",3,"普通","成对 +8可信度",0x1f399c318cf9a4c1a733,0x001030d4d4e0f000,8),
    ("众者之冠",4,"普通","三方 +12可信度",0x3769b4218cf9e4c1a71b,0x001030f4d4e87000,5),
    ("镜中之冠",5,"普通","双发 +10可信度",0x1d399c319cf1a4c1a737,0x001030f0d4e07000,1),
    ("流淌之冠",4,"普通","连环 +12可信度",0x3f39b42184f9a4d1a733,0x001030d4d4e87000,7),
    ("同乐之冠",4,"普通","同族 +10可信度",0x3f39bc218cf1a4c1a733,0x001030d4d4e07000,11),
    ("孪生之冠",3,"普通","成对 +50传闻",0x83699f219cc68cac6ef2,0x001050d4f0ccf000,8),
    ("三位之冠",4,"普通","三方 +80传闻",0x0b79bd219cc684fd6e50,0x001070d4f0e8f000,4),
    ("默契之冠",4,"普通","双发 +60传闻",0x8b299d359cc08cfdee12,0x001070d4f0ccf000,7),
    ("承继之冠",4,"普通","连环 +60传闻",0x1b789521de02dc7de2f0,0x001070d4f0e87000,1),
    ("血亲之冠",4,"普通","同族 +60传闻",0x0b789d21de84cc7df2b0,0x001070d4f0cd7000,0),
    ("辐射",3,"普通","每张 都会 计分",0x2b79b4e498d67cc9e0c2,0x0010f0c8e8e82800,1),
    ("白银生长",6,"普通","结束 4则 秘密线索",0x337bb52192f585089f3c,0x00307070d4f03000,7),
    ("节俭",5,"普通","剩余 弃牌 +25传闻",0x33393731a4b594dc83ec,0x00083092d4697000,-1),
    ("平民史观",5,"普通","弃牌 印记 5则",0x05743ca2eebd5451e1ba,0x0000eccccdcd6a00,-1),
    ("节律之冠",5,"普通","连环 +15传闻",0xa73c9e30f286c6dc4b98,0x000054b2e8e87000,-1),
    ("上流阶层",4,"普通","人物 +30传闻",0xb27292a3265db331c799,0x00d0b0e8f1727000,0),
    ("首秀",5,"普通","人物 +6可信度",0x035f9f3c0cbc7c8c7b10,0x0010d096b292f000,11),
    ("穷途之冠",5,"普通","弃牌 2时 +15可信度",0x2968b7a5ce59e459a368,0x001030d4d4f0b200,-1),
    ("同谋",4,"普通","每有 知情者 +3可信度",0xa36997259216c678e673,0x001070d4d8ec0000,11),
    ("偶合之冠",4,"普通","偶数 +4可信度",0xbc4994ef90c66ec0a4cf,0x0000b0e4a4b84500,-1),
    ("奇巧之冠",4,"普通","奇数 +31传闻",0x3465bca790d51ccd96c9,0x0000d2e4e4b90300,-1),
    ("特权",4,"普通","手牌 上限 +1",0x224832edf374d53749d2,0x0080a070f84c2600,-1),
    ("挑剔",4,"普通","弃牌 次数 +1",0x0660bf67d2268b5e1d3c,0x0000ccacca506000,-1),
    ("衔尾之冠",4,"普通","印记 2张 弃牌",0x216d97248e39a675b372,0x001070d4d4f07100,1),
    ("双射之冠",5,"普通","成对 获得 +8可信度",0x93321a4f26cc765cf239,0x0030f06870f0f000,-1),
    ("两面派",5,"普通","胜利 ×0.1 3则",0x88339cf91cc9ce3d8d31,0x0040e4e4e6e6f000,1),
    ("互斥集",3,"普通","不少于2张 不同 +60",0x8b3a1fa6660c6664d91f,0x0000e8c4d4d2c400,11),
    ("笼络",5,"普通","连环 3张 族色 +50",0x827a1fe52e0c3470ff07,0x0000e8aaaaeacc00,-1),
    ("饱和集",5,"普通","5张 均参与 +4",0x806f1ff87d896ea82217,0x0000e8b2d0c8cc00,11),
    ("二进之冠",4,"普通","只有2张 +15可信度",0x996b1ba5ac6c84e4dce4,0x0010b2b2b2b0b400,-1),
    ("弃子之冠",3,"普通","不计分 +20传闻",0x89799db196358634c772,0x001070d5d4e46000,-1),
    ("储君之冠",5,"普通","未强化 +3传闻 +2可信度",0xb12c17b4ee1ed4d8c589,0x000033d4d4cc7000,1),
    ("火漆收藏家",6,"罕见","火漆 ×0.1",0x253e36b255b36e11e03b,0x000c6cdcd0cc1c00,-1),
    ("宽容",7,"罕见","同族 连环 4张",0x3c7934e1acc664d067cb,0x003070a8e8687400,-1),
    ("同盟",7,"罕见","月牙 蔷薇 雪花 羽毛 同一花色",0x93198b780c29fcf7850f,0x0010f09296f0c400,1),
    ("交易",7,"罕见","手牌 -1 弃牌 +3",0x13588fe94e0dac7ec1a5,0x0010f09296f2d400,-1),
    ("背叛者",6,"罕见","弃掉 人物 +5",0x873c9e30c6d2961cfb1a,0x001010d2d0c8f200,-1),
    ("奇数至上",8,"罕见","奇数 额外 触发",0xa16b37a53684b61db0da,0x0000e88e9ed42800,1),
    ("偶数至上",6,"罕见","偶数 额外 触发",0x0b393d31b2a2de5668cb,0x0010d496e8cc4400,11),
    ("跳跃",7,"罕见","相隔 连环 点数",0xb27193618c6d9cccdb98,0x0010b0f0e8723200,-1),
    ("混沌之冠",6,"罕见","混沌 +25传闻",0x3631b3338e9994d99d98,0x0030783070706800,-1),
    ("博爱",7,"罕见","牌组 添加 ×0.25",0x96e79a4e864c9e1d9b18,0x0030e0eae8383000,-1),
    ("混沌召唤",6,"罕见","开始 增加 混沌",0x33381331b99c759ce78c,0x001418f0f0d46800,-1),
    ("幸运之冠",5,"罕见","25% 等级 提升",0x09689fa5ce18f479e2e1,0x001072d4d4e8e000,3),
    ("最后一战",6,"罕见","最后 出牌 ×3",0xa2cb174d38fc34c8f2cc,0x0080b9c8969a8000,-1),
    ("职业酒客",6,"罕见","拉格 1则 饮用",0x263b35b130997799a13b,0x000818f8f0d87800,1),
    ("蛰伏者",7,"罕见","每有2张 印记 ×0.15",0x33383271f3c6970e5a9c,0x00107070e8f06400,1),
    ("吞噬之冠",7,"罕见","移除 印记 ×0.1",0xb13f933007fd8644ff80,0x001230307090b000,0),
    ("公信之冠",6,"罕见","等级 总和 ×2",0x3664926659c339cf3936,0x0030705470704800,-1),
    ("偏爱之冠",7,"罕见","4次 双发 等级",0x343cb2f0d9b70995659c,0x0030705470e86800,-1),
    ("初衷之冠",4,"罕见","连续 散证 5则",0xb860906deef8e681a31f,0x0030a0f055f07000,1),
    ("高等教育",5,"罕见","每有1级 +15传闻",0x2239b67192791e31ba5b,0x008070d8f0a89600,-1),
    ("强盗",6,"罕见","摧毁 +20传闻",0x343532f0e349c63dccdc,0x00807878f8c03800,0),
    ("刺客",6,"罕见","完整牌组 +10可信度",0x343132f1e349c62dcedc,0x0080f878f8c03800,7),
    ("投机者",6,"罕见","契机 ×0.2",0x8b639ea7cf18c61b2266,0x008cc8a8f4687400,1),
    ("守财奴",6,"罕见","上限 +2 出牌 -1",0x1a581939ee51d46b6bb1,0x00307232c0c6d600,1),
    ("稳定结构",6,"罕见","刚好 不参与 +10",0x1c6918eda92c349df399,0x0010706870cccc00,-1),
    ("亲与爱",8,"稀有","同族 ×2可信度",0x839c1f187809fc3ff0f0,0x0000e0c0c2ca0a00,11),
    ("顺与从",8,"稀有","连环 ×3可信度",0x90609be3df6d940198bf,0x0020a0b02bf27000,-1),
    ("群像",5,"稀有","均视为 人物",0x0b5ab46d4b443da972cb,0x00103048facece00,1),
    ("安可",6,"稀有","人物 额外 触发",0x030f9f2a0cfa7ccc7b14,0x0010d096b292f000,11),
    ("孤行之冠",8,"稀有","未被计分 +4",0x3a6ab42d6c79a4e1b714,0x0030b2f054f0b200,7),
    ("独角之冠",8,"稀有","散证 印记 随机",0x98781aa96e59e678a729,0x0030e8f0d4f07000,0),
    ("全成就者",8,"稀有","初始 印记 ×0.3",0x097a9fa94e583479f348,0x003070b4b4e2e200,7),
    ("苦修",8,"至高","剩余 弃牌 ×0.3",0x2764b434d2d2dbc989b9,0x0010d4d4cc787000,-1),
    ("加冕",8,"至高","计分 K与Q ×2",0x1c69b8e5896b3c65b265,0x00107070f0e8cc00,0),
    ("好事之徒",8,"至高","更换 商品 +20 ×0.1",0xbb6c9124c7ec4e40ef0b,0x001031b270f0d400,-1),
    ("奸细",8,"至高","摧毁 人物 ×0.3",0x373d3231a309d60decdc,0x006078f8f8c03800,0),
    ("赋权",3,"火漆印章","重啸 2张 +4",0x7514f29a7a29a0f798d8,0xf40f6df8e0590f39,0),
    ("升格",3,"火漆印章","劫夺 2张 +30",0x5d15588ab8acf0d778d8,0xf41f61e0e0790f39,0),
    ("炼金",3,"火漆印章","形变 任意花色",0x5711d809b8a798d738de,0xf40f79d0e0610f39,0),
    ("溢流",4,"火漆印章","线索 加倍 最高20",0xd7055c0e983c58f770f8,0xf41f71c4c0710f39,0),
    ("结晶",2,"火漆印章","3张 雪花",0x5515588aba2c727770fc,0xf40f71e0f0710f39,0),
    ("振翅",2,"火漆印章","3张 羽毛",0x7715f208924d9a7d38dc,0xf40f71d8f8790f39,0),
    ("生息",2,"火漆印章","3张 蔷薇",0x7535f0a0ba87925f18f8,0xf41f73f8e8710f39,0),
    ("趋光",2,"火漆印章","3张 月牙",0xdf45580638a670f770da,0xf41f61c0e0710f39,0),
    ("嬗变",3,"火漆印章","混沌 +50 无点数",0x5755da2212a63a57787c,0xf40f61d0f4710f39,0),
    ("熄迹",3,"火漆印章","蛰伏 ×1.5",0x7734d220fa24e25dd0fc,0xf40f65f098690f39,0),
    ("献礼",3,"火漆印章","献身 25% 摧毁",0x51155988b8ad727772f8,0xf40f71f0f4710f39,0),
    ("枷锁",3,"火漆印章","挟持 3则",0x57455a0e3a3c90d774da,0xf40f69f0f0790f39,0),
    ("威慑",5,"火漆印章","恐惧 +50传闻",0x5d45588cba8cc25dde78,0xf40f63e0d4790f39,0),
    ("矫饰",6,"火漆印章","狡猾 +10可信度",0x37155208ba0cd67f6cf8,0xf40f71f0f8710f39,0),
    ("取悦",7,"火漆印章","愉悦 ×1.5",0x77655206ba26507778dc,0xf40f73d0d8790f39,0),
    ("裂变",5,"火漆印章","复制 1张",0x3535d082d88f68df3cd8,0xf40f71f4f0790fb9,0),
    ("机遇",3,"火漆印章","契机 20% 7%",0x7d3570a23a86b25f32d8,0xf40f61e8e4710f39,0),
    ("衰变",3,"火漆印章","摧毁 2张",0x1d55588c38acf27762f8,0xf40f61e0f0610f39,0),
    ("琥珀拉格",3,"拉格汽水","成对 等级 +15 +2",0x621d63589969f36670e9,0xf896321b9b8f9d96,1),
    ("三花拉格",3,"拉格汽水","三方 等级 +20 +2",0x7011eadcb3687b631aac,0x98b8863b39978f2b,1),
    ("烟熏拉格",3,"拉格汽水","三二互证 等级 +25 +3",0x6390cfbb099e6b1a70c6,0xb8989c9f9393cf2b,1),
    ("四彩拉格",3,"拉格汽水","四家族 等级 +40 +4",0x72104bfce3ccf34e42cc,0x98bc9233bb9bcd75,1),
    ("同心拉格",3,"拉格汽水","同族 等级 +15 +3",0x70142bfec39e6b0e58cc,0xb8b89eb39b9bcfab,0),
    ("五月拉格",3,"拉格汽水","连环 等级 +30 +3",0x7014e3cec3467b8e5acc,0xb8b49693399bcf29,1),
    ("双料拉格",3,"拉格汽水","双发 等级 +20 +2",0x611067f6c3563ace78c6,0x98a89c9fb99bcf55,1),
    ("完美拉格",3,"拉格汽水","族中秘闻 等级 +40 +5",0x609c4bfac39b1b0e58ec,0xb8a88eb3a79bcf2b,0),
    ("孤独拉格",3,"拉格汽水","散证 等级 +10 +2",0x6118cf19d791cd98cec6,0xb8a89c95cfcbcb8c,1),
)


# 流淌之冠实价 4→9，狂热与愉悦同价。必须先读同格词条，禁止用差价区分两者。
PREMIUM={"":0,"恐惧":2,"狡猾":3,"愉悦":5,"狂热":5}
GRADES=("普通","罕见","稀有","至高")

# 静默廊道实测卡面带有背景和稀有度边框，原图的指纹不能直接命中。这里分别保留 24 种
# 独立识别出的货架指纹，只含 80 位低频、64 位梯度和色相，无图片、画面文字或账号信息。
DESK={
    "亲与爱":(0x9f8c1f48fc0d8c3e3c70,0x553760d1c24f4515,11),
    "同心拉格":(0x2918bf0cb38fb127f4d,0xd8dcd69adbc9ca7a,1),
    "琥珀拉格":(0x42194ef9abc9b3c23671,0xf8da9a9b8dcdce6e,1),
    "孤独拉格":(0x2318f738ba89bd6dccc,0xd8dcdcc6cfefe66c,1),
    "同乐之冠":(0xbf29b42194b264f1a4f3,0x5511715474717115,11),
    "完美拉格":(0x43918f32833a7b199f4d,0xd8d4ce93d7cfce7a,1),
    "双子之冠":(0xbf29b42184f264b1a6f3,0x5511705464717115,8),
    "公信之冠":(0xbf44b2e6d1c6698d9134,0x5531557179794915,-1),
    "双料拉格":(0x3718ff6ab52731262cd,0xd8d4d4cf95cde672,1),
    "献礼":(0x2d143b8a2f87ad67ed1,0xf08e317070b3cf78,0),
    "强盗":(0x3d903699e613cc7e4c3c,0x556d787550645915,0),
    "笼络":(0x8fda3fc5670e2600712f,0x5571e8ac94d24615,-1),
    "矫饰":(0x20f042b8f2f87ad67cd1,0xf08e397078b1cf78,0),
    "二进之冠":(0xbbc9b30dc4c62cce64cc,0x5573725272726515,-1),
    "同谋":(0xbf09b50996360e727c72,0x551178d048684515,11),
    "生息":(0x20e042b8b2f87bd67ed1,0xf08e317870b9cf78,0),
    "三花拉格":(0x4151cbf8e348e34f2f0d,0xc8dc87b99987ce7a,1),
    "饱和集":(0xbf883f48fd0b4cb2012f,0x557160f4e66c4615,11),
    "赋权":(0x28d042bac2f93bf63ad1,0xf08e347860bdcf78,0),
    "机遇":(0x9e042a8f2f87ad67ed1,0xf08e317470b5cf78,0),
    "加冕":(0xbf59b0e163466cb264b2,0x55117175706c4715,0),
    "蛰伏者":(0xbf19352172c7a34ed42c,0x551171717c514515,1),
    "守财奴":(0xbf983d29ecd7844a11a5,0x5531727050524515,1),
    "升格":(0x8c042f8b2f87bd67ed1,0xf08e257060bdcf78,0),
}


@dataclass(frozen=True)
class Item:
    """公开商品的离线索引。基价以本局秘密线索计，关键词用于分辨近似名称。"""
    name:str
    base:int
    family:str
    rarity:str
    terms:tuple
    picture:tuple

    @property
    def notes(self):
        """返回条目说明、搭配建议和额外获取条件，屏幕识别仍只读取原有特征词。"""
        effect,tip=gambit_guide.NOTES.get(self.name,("效果待核对",""))
        return effect,tip,gambit_guide.UNLOCK.get(self.name,"")

    def cost(self,trait=""):
        """根据已确认的情绪返回预期价，只供交叉校验，不能替代画面实际出价。"""
        if trait not in PREMIUM or (trait and self.family!="知情者"):
            raise ValueError("未识别的商品词条组合")
        return self.base+PREMIUM[trait]


ITEMS={n:Item(n,p,"知情者" if grade in GRADES else grade,grade if grade in GRADES else "",
              tuple(keys.split()),(freq,edges,tone)) for n,p,grade,keys,freq,edges,tone in _ROWS}


# 交易前由原始图鉴提供合法名。每次仍从对应价签和货位实际取证。
from modules.recovery import ocr_review
ocr_review.register_terms(ITEMS)


def _clean(text):
    """规范全角、空白和分隔符，保留效果加减和乘号，不把近形字全局映射成另一件商品。"""
    # 国服货架实拍“互斥集”，沿用旧名检索时仍指向同一条目。
    raw=re.sub(r"[^\u4e00-\u9fff0-9A-Z+×%.\-]","",unicodedata.normalize("NFKC",text).upper())
    return "互斥集" if raw=="相冲突集" else raw


def lookup(name):
    """查找完全同名的商品。无记录时返回空，不自行找价格相近的替代品。"""
    return ITEMS.get(_clean(name))


def search(query="",family="全部"):
    """界面用的图鉴检索。可按类别、基价、名称或说明筛选，容许错字，结果不具有选购权限。"""
    raw=_clean(query[:40])
    matches=[]
    for item in ITEMS.values():
        if family not in ("全部",item.family):
            continue
        if raw.isdigit():
            if raw!=str(item.base):
                continue
            score=1
        elif not raw or raw==item.name:
            score=4
        elif raw in item.name:
            score=3
        elif raw in _clean("".join(item.terms)+item.family+item.rarity+"".join(item.notes)):
            score=2
        else:
            score=SequenceMatcher(None,raw,item.name,autojunk=False).ratio()
            if score<(.5 if len(raw)==len(item.name)==2 else .66):
                continue
        matches.append((score,item))
    return tuple(item for _,item in sorted(matches,key=lambda row:-row[0]))


def signature(tile):
    """用归一化亮度的低频系数符号和九宫格主色，输出两个哈希和色调，不能还原图案。"""
    if tile is None or not tile.size or min(tile.shape[:2])<24:
        return None
    reduced=cv2.resize(tile[:,:,:3],(32,32),interpolation=cv2.INTER_AREA)
    gray=cv2.cvtColor(reduced,cv2.COLOR_BGR2GRAY)
    if gray.std()<9:
        return None
    dct=cv2.dct(gray.astype(np.float32))[:9,:9].reshape(-1)[1:]
    # 弱化绘制边缘和缩放造成的一两个像素偏移。低频 80 位，横向比较另取 64 位。
    small=cv2.resize(gray,(9,8),interpolation=cv2.INTER_AREA)
    colors=cv2.cvtColor(reduced,cv2.COLOR_BGR2HSV)
    mask=(colors[:,:,1]>44)&(colors[:,:,2]>95)
    hist=np.bincount((colors[:,:,0][mask]//15).reshape(-1),minlength=12)
    def pack(mask):
        """二进制标志按固定顺序压缩到整数，便于快速统计不同位数。"""
        return int.from_bytes(np.packbits(mask,bitorder="big").tobytes(),"big")
    return pack(dct>np.median(dct)),pack(small[:,1:]>small[:,:-1]),int(hist.argmax()) if hist.sum()>=25 else -1


def nearest(value,families):
    """按两个指纹的汉明距离及色相差排序，返回候选名称和距离。越小越接近。"""
    if value is None:
        return []
    freq,edges,tone=value
    result=[]
    for item in ITEMS.values():
        if item.family not in families:
            continue
        a,b,c=item.picture
        # 色相只作辅助。亮度造成的颜色偏移不能压倒两份结构特征。
        delta=abs(tone-c)
        color=min(delta,12-delta) if c>=0 and tone>=0 else 0
        result.append((item.name,(a^freq).bit_count()+(b^edges).bit_count()+color))
    return sorted(result,key=lambda row:row[1])


def identify(value,families):
    """只采用唯一且明显领先的模板。最多 32 位差异且至少领先下一项 7 位才返回名称。"""
    scores=nearest(value,families)
    if not scores or scores[0][1]>32 or len(scores)>1 and scores[1][1]-scores[0][1]<7:
        return None
    return scores[0][0]


def identify_native(value,families):
    """只在实机卡面指纹差异至多六位且领先次选至少三位时返回名称。多次实测同瓶差两位。"""
    if value is None:
        return None
    freq,edge,hue=value
    candidates=[]
    for name,(a,b,c) in DESK.items():
        if ITEMS[name].family not in families:
            continue
        hue_gap=abs(hue-c) if hue>=0 and c>=0 else 0
        distance=(freq^a).bit_count()+(edge^b).bit_count()+min(hue_gap,12-hue_gap)
        candidates.append((distance,name))
    candidates.sort()
    if not candidates or candidates[0][0]>6 or len(candidates)>1 and candidates[1][0]-candidates[0][0]<3:
        return None
    return candidates[0][1]


def picture(frame,slot,*,place=None):
    """提取同一货位的图案辅助证据。不同卡框位置和尺寸分开测量，冲突时退回文字。"""
    if frame is None or frame.shape[:2]!=(1080,1920) or type(slot) is not int or not 0<=slot<=3:
        return None
    # 第二包厢实机卡框左上约 (443,285)，列距 540、行距 222。知情者图标居中且透明，
    # 另两类使用整张竖图。排除公共卡框、稀有度和邻位说明，只保留图案内部。
    from modules.vine import geometry, shelf
    if place is None:
        page=geometry.sections(frame,((634,420,950,726),(1174,420,1490,726),(336,41,394,86)))
        place=shelf.grid(page,frame)[slot]
    if place is None:
        return None
    x,y=510+place[0],388+place[1]
    names=set()
    for w,h,families in ((54,54,("知情者",)),(60,60,("知情者",)),(60,91,("火漆印章","拉格汽水"))):
        view=frame[y-h:y+h,x-w:x+w]
        value=signature(view)
        result=identify_native(value,families) or identify(value,families)
        if result:
            names.add(result)
    return next(iter(names)) if len(names)==1 else None


@lru_cache(maxsize=512)
def _near_titles(raw):
    """短名字容许一个错字，但至少保留一半字形。长名字相似到三分之二才进入下一步。"""
    if not 2<=len(raw)<=8:
        return ()
    out=[]
    for item in ITEMS.values():
        if abs(len(item.name)-len(raw))>1:
            continue
        similarity=SequenceMatcher(None,raw,item.name,autojunk=False).ratio()
        if similarity>=(.5 if len(item.name)==len(raw)==2 else .66):
            out.append((item,similarity))
    return tuple(out)


def held_title(title,body):
    """识别已持有知情者。出售报价与买价不同，只以标题和同一张详情的效果互证。"""
    raw=_clean(title)
    exact=ITEMS.get(raw)
    if exact:
        return exact if exact.family=="知情者" else None
    # 原帧及五种局部取景都把“孪生”读成“李生”。只有“成对”和“+50传闻”
    # 这样的两条独立词条都吻合且只剩一种解释时才采纳，不能把李字全局改成孪。
    details=_clean(body).replace("传间","传闻").replace("X","×")
    supported=[]
    for item,_ in _near_titles(raw):
        if item.family!="知情者":
            continue
        hits={term for term in item.terms if term and term in details}
        if len(hits)>=2 and 2*len(hits)>=len(item.terms):
            supported.append(item)
    return supported[0] if len(supported)==1 else None


def match(title,body,price,trait="",*,picture=None,rarity=None,verified=True):
    """用同一格的名称、特征、价格和图案投票，返回唯一候选。低分、缺价或多个同分候选均返回空。"""
    if type(price) is not int or trait not in PREMIUM or type(title) is not str:
        return None
    raw=_clean(title)
    exact=ITEMS.get(raw)
    # 两个完整名称冲突不能只凭其中一个放行。空白名称不因一张近似图案自动入选。
    if not raw or exact and picture and exact.name!=picture:
        return None
    candidates=((exact,1.),) if exact else _near_titles(raw)
    # 只纠正同格效果说明里的常见字形，不能用该替换去改商品名称、按钮或价签。
    details=(_clean(body).replace("传间","传闻").replace("换持印记","挟持印记").replace("X","×"))
    ranked=[]
    for item,similarity in candidates:
        if (trait and item.family!="知情者") or price!=item.cost(trait):
            continue
        if rarity in GRADES and rarity!=item.rarity or picture and picture!=item.name:
            continue
        known=bool(picture and picture==item.name)
        found=sum(term in details for term in item.terms)
        # 名称非精确时至少两段正文或同一格的唯一图案作证。
        supported=found>=2 and found*2>=len(item.terms)
        if not ((exact and verified) or known or supported):
            continue
        grade=similarity+.28*known+.22*found/max(1,len(item.terms))
        ranked.append((grade,item))
    ranked.sort(key=lambda row:row[0],reverse=True)
    # 相似度差不足 0.09 的两个商品留给下一帧，不能按原始列表顺序决胜。
    if not ranked or len(ranked)>1 and ranked[0][0]-ranked[1][0]<.09:
        return None
    return ranked[0][1]
