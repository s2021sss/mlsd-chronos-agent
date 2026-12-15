"""Онлайн-метрики пилота по таблице `plans` (раздел 2.1): решения пользователя по элементам.

Кнопки «Подтвердить», «Изменить» и «Отменить» действуют на весь план, а метрики считаются по
элементам. Поэтому решение по элементу выводится так:

- план подтверждён (`done`, `failed`): элемент принят без правок, если исполнитель выполнил его
  в том виде, в каком его предложила модель. Если пользователь перенёс встречу кнопкой
  «Перенести на …», элемент исправлен;
- план отменён кнопкой (`cancelled`): все элементы отменены;
- план отправлен на исправление (`edited`): элемент, который без изменений повторился в плане
  после исправления, учитывается в том плане, а остальные элементы исправлены. Если исправления
  так и не пришло, исправлены все элементы;
- план после исправления (`previous_plan_id` заполнен): учитываются только элементы, которые
  повторяют элементы исправленного плана. Остальные это и есть исправления, они уже учтены
  в исправленном плане как исправленные элементы;
- план без решения (`pending`, `executing`, `superseded`): элементы в метрики не входят.

Встречи, которые бот убрал из плана, потому что пользователь не организатор, пользователю
не показывались и в метрики не входят.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from chronos_agent.service.storage import PlanRecord

ACCEPTED, EDITED, CANCELLED = "accepted", "edited", "cancelled"
CONFIRMED_STATUSES = ("done", "failed")
UNDECIDED_STATUSES = ("pending", "executing", "superseded")
ITEM_IDENTITY_FIELDS = ("op", "type", "title", "start", "end", "target")
# Поля, которые не меняет перенос кнопкой «Перенести на …»: по ним видно, что это та же запись.
RECORD_FIELDS = ("op", "type", "title", "target")


def same_item(first: dict, second: dict) -> bool:
    """Элементы совпадают по операции, типу, названию, времени и цели."""
    return all(first.get(name) == second.get(name) for name in ITEM_IDENTITY_FIELDS)


def _contains(items: Sequence[dict], item: dict) -> bool:
    return any(same_item(item, other) for other in items)


def _same_record_in(items: Sequence[dict], item: dict) -> bool:
    return any(all(item.get(name) == other.get(name) for name in RECORD_FIELDS) for other in items)


def element_decisions(plans: Sequence[PlanRecord]) -> Counter:
    """Число элементов, принятых без правок, исправленных и отменённых.

    Args:
        plans: все планы за период, вместе с исправленными и их исправлениями. Записи с
            исходом не «план» пропускаются.

    Returns:
        Counter с ключами `accepted`, `edited`, `cancelled`.
    """
    by_id = {plan.plan_id: plan for plan in plans}
    follow_ups = {plan.previous_plan_id: plan for plan in plans if plan.previous_plan_id}
    decisions: Counter = Counter()
    for plan in plans:
        if plan.outcome != "plan" or plan.status in UNDECIDED_STATUSES or plan.status == "closed":
            continue
        shown = plan.prediction["items"]
        previous = by_id.get(plan.previous_plan_id or "")
        if previous is not None:
            shown = [item for item in shown if _contains(previous.prediction["items"], item)]
        # Элементы, которые бот убрал из плана (пользователь не организатор), не показывались.
        shown = [item for item in shown if _same_record_in(plan.items, item)]
        if plan.status in CONFIRMED_STATUSES:
            for item in shown:
                decisions[ACCEPTED if _contains(plan.items, item) else EDITED] += 1
        elif plan.status == "cancelled":
            decisions[CANCELLED] += len(shown)
        elif plan.status == "edited":
            follow_up = follow_ups.get(plan.plan_id)
            repeated = follow_up.prediction["items"] if follow_up is not None else []
            decisions[EDITED] += sum(not _contains(repeated, item) for item in shown)
    return decisions


def element_rates(decisions: Counter) -> dict[str, float | None]:
    """Acceptance rate, edit rate и cancel rate по итогам `element_decisions`."""
    total = decisions[ACCEPTED] + decisions[EDITED] + decisions[CANCELLED]
    if total == 0:
        return {"acceptance_rate": None, "edit_rate": None, "cancel_rate": None}
    return {
        "acceptance_rate": decisions[ACCEPTED] / total,
        "edit_rate": decisions[EDITED] / total,
        "cancel_rate": decisions[CANCELLED] / total,
    }
