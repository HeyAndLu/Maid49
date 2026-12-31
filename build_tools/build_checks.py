"""便携包的静态接口核对。只分析待封源码字节，不导入或调用任何游戏业务模块。"""
from __future__ import annotations

import ast
import builtins
import inspect
import symtable


_SPECIAL = set(vars(builtins)) | {"__file__", "__cached__", "__builtins__", "__spec__", "__loader__", "__package__"}
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTION, ast.Lambda, ast.ClassDef)


def _module(path):
    """将归档内的 Python 相对路径换成真实导入名，包本身使用目录名。"""
    return path[:-3].replace("/", ".").removesuffix(".__init__")


def _parent(module, node, package):
    """展开 from 的相对路径；越过项目包边界时构建失败。"""
    if not node.level:
        return node.module or ""
    root = module.split(".") if package else module.split(".")[:-1]
    if node.level > len(root):
        raise ValueError(f"{module}:{node.lineno} 相对导入越过包边界")
    return ".".join(root[:len(root) + 1 - node.level] + ([node.module] if node.module else []))


def _signature(fn):
    """用定义的参数种类和必填性构造签名，不对源码中的默认值或类型注解求值。"""
    p = inspect.Parameter
    args = fn.args
    pos = args.posonlyargs + args.args
    mandatory = len(pos) - len(args.defaults)
    params = [p(arg.arg, p.POSITIONAL_ONLY if i < len(args.posonlyargs) else p.POSITIONAL_OR_KEYWORD,
                default=p.empty if i < mandatory else None) for i, arg in enumerate(pos)]
    if args.vararg:
        params.append(p(args.vararg.arg, p.VAR_POSITIONAL))
    for arg, value in zip(args.kwonlyargs, args.kw_defaults):
        params.append(p(arg.arg, p.KEYWORD_ONLY, default=p.empty if value is None else None))
    if args.kwarg:
        params.append(p(args.kwarg.arg, p.VAR_KEYWORD))
    return inspect.Signature(params)


def _globals(data, path):
    """按解释器符号表查每个作用域，包括生成式和嵌套函数，避免把形参和闭包当作未定义。"""
    root = symtable.symtable(data.decode("utf-8-sig"), path, "exec")
    known = _SPECIAL | {s.get_name() for s in root.get_symbols()
                        if s.is_assigned() or s.is_imported() or s.is_namespace()}
    missing = set()
    scopes = [root]
    while scopes:
        table = scopes.pop()
        scopes.extend(table.get_children())
        missing.update(s.get_name() for s in table.get_symbols()
                       if s.is_referenced() and s.is_global() and s.get_name() not in known)
    return missing


def _bindings(scope, module, package):
    """收集本层绑定。None 表示局部值或动态对象，遮蔽外层的同名函数和模块别名。"""
    names = {}
    if isinstance(scope, (*_FUNCTION, ast.Lambda)):
        args = scope.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg:
                names[arg.arg] = None
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        if isinstance(node, _SCOPES):
            if not isinstance(node, ast.Lambda):
                names[node.name] = node
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, ast.Import):
            for item in node.names:
                key = item.asname or item.name.split(".")[0]
                names[key] = item.name if item.asname else key
        elif isinstance(node, ast.ImportFrom):
            parent = _parent(module, node, package)
            for item in node.names:
                names[item.asname or item.name] = parent + "." + item.name
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names[node.id] = None
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names[node.name] = None
        todo.extend(ast.iter_child_nodes(node))
    return names


class _References(ast.NodeVisitor):
    """核对本地导入、模块成员及能静态定位的函数调用，动态分派不推测签名。"""

    def __init__(self, path, symbols, errors, counts):
        """symbols 是每个模块的顶层导出表。按文件记录位置，集中报出全部问题。"""
        self.path = path
        self.module = _module(path)
        self.package = path.endswith("/__init__.py")
        self.symbols = symbols
        self.errors = errors
        self.counts = counts
        self.locals = symbols[self.module]

    def error(self, node, text):
        """同一个表达式可能同时出现在成员检查和调用检查中，只报一次。"""
        self.errors.add(f"{self.path}:{node.lineno} {text}")

    def visit_ImportFrom(self, node):
        """检查显式导入的成员或子模块，函数内部的延迟导入也必须能解析。"""
        parent = _parent(self.module, node, self.package)
        if parent not in self.symbols and parent.partition(".")[0] in self.symbols:
            self.error(node, "缺失模块 " + parent)
        if parent in self.symbols:
            for item in node.names:
                name = parent + "." + item.name
                self.counts["本地导入"] += 1
                if name not in self.symbols and item.name not in self.symbols[parent]:
                    self.error(node, "缺失导入 " + name)

    def visit_Import(self, node):
        """本地包下的点分模块名必须在本批存在。"""
        for item in node.names:
            if item.name.partition(".")[0] in self.symbols:
                self.counts["本地导入"] += 1
                if item.name not in self.symbols:
                    self.error(node, "缺失模块 " + item.name)

    def scope(self, node):
        """默认表达式在外层执行；函数体中的同名形参和局部导入只在该层有效。"""
        old = self.locals
        if not isinstance(node, ast.ClassDef):
            for field in (*node.args.defaults, *node.args.kw_defaults):
                if field is not None:
                    self.visit(field)
        if not isinstance(node, ast.Lambda):
            for deco in node.decorator_list:
                self.visit(deco)
        self.locals = {**old, **_bindings(node, self.module, self.package)}
        for item in node.body if isinstance(node.body, list) else (node.body,):
            self.visit(item)
        self.locals = old

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = scope

    def visit_ClassDef(self, node):
        """方法体从外围函数或模块取全局名，不把类中同名方法当作裸函数。"""
        for child in (*node.decorator_list, *node.bases, *node.keywords, *node.body):
            self.visit(child)

    def _resolve(self, node):
        """仅追踪明确的本地模块、静态别名和函数定义，不展开任意对象的属性。"""
        if isinstance(node, ast.Name):
            value = self.locals.get(node.id)
        elif isinstance(node, ast.Attribute):
            parent = self._resolve(node.value)
            if not isinstance(parent, str) or parent not in self.symbols:
                return None
            name = parent + "." + node.attr
            if name in self.symbols:
                return name
            exports = self.symbols[parent]
            if isinstance(node.ctx, ast.Load):
                self.counts["模块成员"] += 1
                if node.attr not in exports and node.attr not in _SPECIAL:
                    self.error(node, "缺失成员 " + name)
            value = exports.get(node.attr)
        else:
            return None
        visited = set()
        while isinstance(value, str) and value not in self.symbols and value not in visited:
            visited.add(value)
            owner, _, field = value.rpartition(".")
            value = self.symbols.get(owner, {}).get(field)
        return value

    def visit_Attribute(self, node):
        """即使只读取常量、异常类型、函数对象而没有立即调用，也检查其声明。"""
        self._resolve(node)
        self.generic_visit(node)

    def visit_Call(self, node):
        """比对已知函数的位置参数、关键字、缺参和重复传参，动态展开只核实可确定部分。"""
        fn = self._resolve(node.func)
        if isinstance(fn, _FUNCTION) and not fn.decorator_list:
            sig = _signature(fn)
            positional = [None for arg in node.args if not isinstance(arg, ast.Starred)]
            keywords = {k.arg: None for k in node.keywords if k.arg is not None}
            partial = len(positional) != len(node.args) or len(keywords) != len(node.keywords)
            self.counts["部分参数" if partial else "调用签名"] += 1
            try:
                (sig.bind_partial if partial else sig.bind)(*positional, **keywords)
            except TypeError as exc:
                self.error(node, f"调用与定义不符 {ast.unparse(node.func)}{sig} · {exc}")
        for arg in (*node.args, *node.keywords):
            self.visit(arg)
        if not isinstance(node.func, ast.Name):
            self.visit(node.func)


def check_sources(files):
    """检查实际待打包字节，返回检查范围。任一确定错误都在生成归档前抛出，不靠 assert。"""
    sources = {k: v for k, v in files.items() if k.endswith(".py")}
    if not sources:
        raise ValueError("缺少待检查的源码")
    symbols, trees, errors = {}, {}, set()
    counts = {"Python文件": len(sources), "本地导入": 0, "模块成员": 0, "调用签名": 0, "部分参数": 0}
    for path, data in sources.items():
        module = _module(path)
        if module in symbols:
            raise ValueError("同名模块 " + module)
        compile(data, path, "exec", dont_inherit=True)
        tree = trees[path] = ast.parse(data, filename=path)
        symbols[module] = _bindings(tree, module, path.endswith("/__init__.py"))
        missing = _globals(data, path)
        if missing:
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in missing:
                    errors.add(f"{path}:{node.lineno} 未定义名称 {node.id}")
    for path, tree in trees.items():
        _References(path, symbols, errors, counts).visit(tree)
    if errors:
        raise ValueError("封包前静态检查未通过\n" + "\n".join(sorted(errors)))
    return counts
