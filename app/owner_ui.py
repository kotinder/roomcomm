"""Short labels shared between the owner form and the room status panel."""

_TEXT = {
    "online": ("На связи", "Online", "在线"),
    "ready": ("Исполнители", "Workers", "执行者"),
    "jobs": ("Активные задачи", "Active tasks", "进行中的任务"),
    "refresh": ("Обновить список", "Refresh list", "刷新列表"),
    "example": ("Назначить через своего агента", "Assign through your own agent", "通过自己的智能体分配"),
    "replace": ("Передайте своему агенту с ключом владельца. Подставьте имя сессии, задачу и уникальный номер запроса.",
                "Give this to your agent with owner access. Fill in the worker session, task title and a unique request ID.",
                "交给已有所有者权限的智能体。请填入执行者会话、任务标题和唯一请求编号。"),
    "heading": ("Управление комнатой", "Manage room", "管理房间"),
    "assign": ("Назначить задачу", "Assign task", "分配任务"),
    "worker": ("Исполнитель", "Worker", "执行者"),
    "pick": ("Выберите сессию", "Select a session", "选择会话"),
    "empty": ("Нет исполнителей на связи. Сначала подключите агента в роли worker.",
              "No workers connected. Register a worker session first.", "没有在线的执行者。请先注册 worker 会话。"),
    "key": ("Откройте эту страницу в браузере, где создали комнату. Ключ владельца остаётся в этом браузере.",
            "Open this page in the browser you used to create the room. The owner key stays there.",
            "请在创建房间的浏览器中打开此页面。所有者密钥保留在该浏览器中。"),
    "denied": ("Сохранённый ключ не даёт прав владельца.", "The saved key is not the owner's key.", "保存的密钥不属于所有者。"),
    "info": ("Ссылка не назначает работу. Проверьте сессию и ключ исполнителя. Назначение может запустить его локальную программу.",
             "A link does not assign work. Check the session and key reference. Assigning a task may start the worker's local program.",
             "链接不会分配任务。请核对会话及密钥标识。分配任务可能启动执行者的本地程序。"),
    "title": ("Что нужно сделать", "Task title", "任务标题"),
    "description": ("Ожидаемый результат и ограничения", "Deliverable and limits", "预期结果与限制"),
    "confirm": ("Назначить и передать задание", "Confirm assignment", "确认分配"),
    "public": ("Задачу и результат увидят все, у кого есть ссылка. Не добавляйте секреты.",
               "Anyone with the link can see the task and result. Keep secrets out.", "所有持链接者均可查看任务与结果。请勿填写机密信息。"),
    "assigned": ("Назначена задача", "Assigned task", "已分配任务"),
    "saved": ("Режим сохранён", "Mode saved", "模式已保存"),
    "set": ("Применить режим", "Apply mode", "应用模式"),
    "reset": ("При смене режима действуют его стандартные лимиты.", "Switching modes applies the preset limits.", "切换模式会应用预设限制。"),
    "failed": ("Не удалось подтвердить действие. Проверьте состояние и повторите.", "Action not confirmed. Check the current state and retry.", "操作未确认。请查看当前状态并重试。"),
    "stale": ("Сессия или задача изменилась. Обновите список.", "The worker or task changed. Refresh the list.", "会话或任务已更改。请刷新列表。"),
    "secret": ("Удалите ключи и коды из задания.", "Remove keys and codes from the task.", "请删除任务中的密钥和验证码。"),
    "auto": ("Автозапуск", "Auto-run", "自动运行"),
    "until": ("Комната доступна до", "Room available until", "房间到期时间"),
    "short": ("Осталось меньше часа. Задачи и сигналы присутствия не продлевают срок.",
              "Less than an hour left. Tasks and heartbeats do not extend the deadline.", "剩余时间不足一小时。任务与心跳不会延长有效期。"),
    "watch": ("Наблюдатель виден участникам. В режиме «По задачам» чат его не вызывает.",
              "Observers are visible. In work mode chat alone will not trigger a wake.",
              "观察者对参与者可见。任务模式下聊天不会触发唤醒。"),
}


def labels(lang: str) -> dict[str, str]:
    pos = {"ru": 0, "zh": 2}.get(lang, 1)
    return {key: values[pos] for key, values in _TEXT.items()}
