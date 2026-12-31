"""咖啡工坊。"""
from modules.management.orchestration import tasks
from ui.desk_theme import INK, DIM, ROSE as TEAL
from ui.widgets import label


class CoffeePage:
    """咖啡工坊。沿用主窗口的任务状态与回调。"""

    def _coffee(self,page):
        """单局按所选关卡实读行程，仅连续推关需要设置整趟上限。"""
        card=self._card(page,"日常营业")
        row = self._row(card)
        label(row,"营业关卡",10,INK,True).pack(side="left",padx=(0,12))
        self.coffee_control=self._combo(row,self.coffee_var,("首个未通关",tasks.coffee.ADVANCE,*(f"第 {i} 关" for i in range(1,8))),14)
        self.coffee_control.pack(side="left")
        self._toggle(card,self.takeover,"只接手当前制作，不开新局").pack(anchor="w")
        row=self.coffee_limit_row=self._row(card)
        label(row,"整趟上限",10,INK,True).pack(side="left",padx=(0,12))
        # 七关实机合计 70 点。原有常用值保留，另列出每个起止区间的实测合计，方便从任意一关接续。
        charges=tasks.coffee.OBSERVED_PRICES
        ranges={sum(charges[i:j]) for i in range(len(charges)) for j in range(i+1,len(charges)+1)}
        self.coffee_limits=("未授权",*map(str,sorted(ranges|{4,8,12,16,20,24,28,35,42,49,56,63})))
        self.coffee_price=self._combo(row,self.coffee_amount,self.coffee_limits,8)
        self.coffee_price.pack(side="left")
        label(row,"空闲行程（点）",9,DIM).pack(side="left",padx=7)
        self.coffee_hint=self._note(card,"",TEAL)
        daily=self._btn(card,"运行日常营业",lambda:self.start_standalone("coffee"),style="Primary",symbol="play")
        daily.pack(anchor="w",pady=(5,2))
        card=self._card(page,"其他营业方式")
        self.coffee_other_hint=self._note(card,"")
        row=self._row(card)
        peak=self._btn(row,"运行峰值营业",lambda:self.start_standalone("peak"))
        peak.pack(side="left")
        fast=self._btn(row,"五杯速刷",lambda:self.start_standalone("fast"))
        fast.pack(side="left",padx=(8,0))
        self.coffee_actions={"coffee":daily,"peak":peak,"fast":fast}
        self._coffee_rendered=None
        self._refresh_coffee()

    def _refresh_coffee(self):
        """仅自动推关显示行程上限。切换模式时主窗口会撤销之前的额度。"""
        takeover=self.takeover.get()
        pushing=not takeover and self.coffee_var.get()==tasks.coffee.ADVANCE
        if self._coffee_rendered==(takeover,pushing):
            return pushing
        if self._coffee_rendered is None or self._coffee_rendered[1]!=pushing:
            if pushing:
                self.coffee_limit_row.pack(fill="x",pady=3,before=self.coffee_hint)
            else:
                self.coffee_limit_row.pack_forget()
        if takeover:
            hint="接手后停在结算或奖励页，不领奖，不花行程。"
            other="峰值营业可接手当前制作。五杯速刷不能接手。"
        elif pushing:
            hint="只挑战未得星的关卡。每关达标后领一次，行程不足或达到上限时停止。"
            other="推关上限仅用于日常营业。切回单局后可选峰值或速刷。"
        else:
            hint="直接开一局，达标后按本关所需行程领奖一次。行程不足就跳过，不补充。月卡按设置领取。"
            other="通关全部 7 个日常关卡后可选峰值营业。五杯速刷从第 7 关第一杯开始，不能接手。"
        self.coffee_hint.configure(text=hint)
        self.coffee_other_hint.configure(text=other)
        self.coffee_actions["coffee"].configure(text="自动推关" if pushing else "接手日常营业" if takeover else "运行日常营业")
        self.coffee_actions["peak"].configure(text="接手峰值营业" if takeover else "运行峰值营业")
        self._coffee_rendered=(takeover,pushing)
        return pushing
