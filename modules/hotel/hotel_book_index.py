"""旅馆启示图鉴。只存书名、封面中部的亮度分布和分区色差，不存图片、位置或列号。

2026-12-28 对照 https://sp.csxylic.com/equipment/#main 装备显示图与标题，
与 https://spcompanion.com/zh-cn/guides/how-to-get-epiphanies/ 交叉核对主题。
图鉴仅供识别。页面内容、勾选、数字和确认按钮必须从实机重新测量。
"""

POOLS={
    '辉煌岁月':('莫戈街惨案','荒岛生存记','奉承与真心','灰姑娘','红舞鞋','银中剑','最后一叶'),
    '窃语与秘辛':('再见，骑士时代','亡者归途','丰草区的理发师','变虫记','少年的烦恼','卑鄙者的王冠','钻石项链'),
    '摩登时代':('枯朽之屋的倒塌','圣骑士之歌','魔犬的诅咒','直到死亡分离我们','雷霆之击','小办事员之死','杀死汝爱'),
}

# 每个字形串按 12×12 等分中的内 8×8，去透明背景。0 是无覆盖格，其余是归一化亮度。
# 后接有效区域亮度均值、标准差、左上/右上/左下/右下各区的红绿及蓝绿色差。
COVERS={
    '最后一叶':('00FKGPHO007JAGBH0CFQQHC30E9KCMP004BF9MO076FJNLB0FEECCM0000KLLM00',176,18,9,-44,4,-21,9,-43,6,-26),
    '枯朽之屋的倒塌':('00TMRJJL00OPQIVO0FBDDGJK0A8DDBG009ABAAF0C799DCI0FGID8CI000LNHF00',48,18,27,-3,36,-4,25,-1,24,-2),
    '少年的烦恼':('07PIPND50JJMMO7B0OLHNP7E0IJQRL59FD9IQGA0JEEHD9F0EDHFI8E00ADDH700',130,23,2,10,8,-2,1,21,11,-4),
    '钻石项链':('00NIVPKM00KJJJJJ0CEPPLEB0ADSOFF008BKDCB0CEGHACB0D9BFFE000068AE00',98,17,116,-41,109,-44,110,-41,114,-39),
    '奉承与真心':('0BCKQFBA0AIRRJBA0BQQQPBBADPPQOAD9EPNLFAD9ENLHCA0CDFGC9C000CEDAF0',93,46,7,-10,6,-9,10,-11,9,-10),
    '圣骑士之歌':('0FRPVND00DLPKKBK0PFL6IDO0PFMCFGIGHL99BM0AAIIFDN07EBA99K0059BCC00',97,19,19,-7,12,4,1,10,8,-3),
    '卑鄙者的王冠':('00FNPH7K00KMQK4K0IJGPM2E0KINOMH00GILOHH09DGFJHG0799DDE0000677700',94,26,52,-16,39,-30,25,-11,17,-22),
    '灰姑娘':('0096899B00CJG67D0IDKBBGF0E4HAAJ00IDI9AK0NOPMJJG0PLKMNP0000OMMQ00',150,36,25,-30,28,-31,13,-16,22,-24),
    '直到死亡分离我们':('0POIJND00MJO98AG01OKB8EI01VJFGHDJONEHHG0GMFFEDH08IGANBF00DA8KH00',112,24,19,-27,13,-29,25,-30,15,-25),
    '莫戈街惨案':('0INKKHM00EILIICR0CJHICBU0EHGH9IQ8EFFD7P09HKDC7V0CEIF7DS00677DJ00',67,23,8,0,11,-6,24,2,8,-5),
    '荒岛生存记':('0LBSQL7F0KBEORKI0HEB87AOKAG9IJJLJDBLEJHDFMJNCCO01FDJEDN000EC98I0',146,24,-10,7,-5,2,-8,6,-5,3),
    '魔犬的诅咒':('0OKLFKIN0NLB4PIO0IF14IHKKFJBCJIEHGONPHM2EI5DHHJ09G97MFE000GFIF50',192,18,-14,6,-14,7,-6,0,-2,-2),
    '雷霆之击':('00LKJIFD00MGOHMG0MEIOIHD0HLPLKH00I6MNKH0G7EK4JD01ALL730000BE7800',136,23,21,-42,29,-52,7,-18,17,-32),
    '杀死汝爱':('00H51BDK00F75GGI0MF76DCB0NG8AFF00LJNICK0HINLICE0LLMQED0000NRMO00',134,28,10,-37,2,-27,3,-17,5,-20),
    '再见，骑士时代':('00QEHOOQ00J1NGJO0L12JEKF0J5BD9J00IHDFIM0ICABFLJ0EHGFEIA000JGIJ00',134,22,3,-14,7,-17,-3,-10,0,-10),
    '红舞鞋':('00JDBITE00SQKHL30AFI8MB60OKBFRH00NM6KQH0DFIDELF0CBDADD0000C8CG00',96,28,33,-13,20,-10,95,-15,72,-13),
    '银中剑':('0JPLLLGA0KMFKNMF0RMCFLKI0OGJIAJAHMGRMKF08BCJNJF0BA9945B0056A8700',117,18,-27,-19,-13,-19,-30,-16,-8,-19),
    '小办事员之死':('00555ENI0065HCOJ0B6BECMI059BFEN00BHHKGM0LEDJJKK0MMIHLPG000NNKO00',102,44,4,0,2,-3,2,-1,2,-2),
    '亡者归途':('00M8BB6I00OKCGKJ0LQFDIH9033LLKH00A9JIFB0F84HCFI0JMNMEH0000IKPS00',134,28,34,-29,-2,-14,14,-15,-10,-5),
    '变虫记':('00LE8KL00CELHFHN0BERL4DT0BFJEAHRB6FHAFM0EEE95AT0IGKKAFV0EB8FIJQ0',68,25,-6,6,0,-1,-6,8,4,-5),
    '丰草区的理发师':('00SLFFKF00ODEEPE0MFQRMJ10J9DJIL00JE7GNJ0CFE4OL40AAEFHI0000BBAB00',152,12,0,-19,-5,-16,5,-19,-2,-16),
}

# 仅新档首次配置且未指定书名时使用，绝不据此覆盖用户已经保存的书。
FIRST={'辉煌岁月':4,'窃语与秘辛':3,'摩登时代':3}
DEFAULT={'摩登时代':('直到死亡分离我们','魔犬的诅咒'),
         '辉煌岁月':('灰姑娘','奉承与真心'),'窃语与秘辛':('钻石项链','亡者归途')}


def requested(mode,theme,level,continuing,books,only):
    """分身和主程序用同一份任务参数。空串沿用游戏状态，明确指定时才能更换已保存的书。"""
    if type(books) is not str or type(only) is not bool:
        raise ValueError('启示设置格式有误')
    if not books and not only:
        return ()
    if mode!='单局' or theme not in FIRST or level<FIRST[theme]:
        raise ValueError('请选择可自选启示的旅馆主题和难度')
    if only and continuing:
        raise ValueError('原局续玩与只设启示不能同时启用')
    titles=tuple(books.split('|'))
    if len(titles)!=2 or len(set(titles))!=2 or any(n not in POOLS[theme] for n in titles):
        raise ValueError('请在这个主题中指定两本不同的启示')
    return titles
