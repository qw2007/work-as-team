"""Work as Team —— 控制层、工作流层、门禁层、监控层、文档层的实现。

包的形状（D1 只落了前三项）：
    contract.py   规格 §11 冻结的三个类型 ＋ Runtime。改它 = 重写系统。
    hooks.py      钩子注册表。模板只能引用这里注册过的名字。
    templates.py  模板加载与校验。模板是数据，不是代码。
    registry.py   （D2）一个盒子一条记录，流程图/控制台/监控的唯一事实来源。
    db.py         （D1）PostgreSQL 连接池。
    main.py       （D1）FastAPI 应用。
"""
