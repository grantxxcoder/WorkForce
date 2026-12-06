"""What the owner is told about a delivery."""

from workforce.models import Delivery


def announcement(delivery: Delivery) -> str:
    """What the owner is told in chat about one delivery."""
    cost = f"It took {delivery.runs} agent runs and cost ${delivery.cost_usd:.2f}."
    extra = f"\n{delivery.detail}" if delivery.detail else ""
    if delivery.sent:
        return (
            f'DELIVERED: "{delivery.title}", {delivery.slides} slides with speaker notes.\n'
            f"Check your email: it was sent to {delivery.sent_to}.\n{cost}{extra}"
        )
    if delivery.file:
        return (
            f'PRESENTATION BUILT, NOT EMAILED: "{delivery.title}", {delivery.slides} slides.\n'
            f"Saved as {delivery.file}.{extra}\n{cost}\n"
            f"/deliver {delivery.brief_id} to try again"
        )
    return (
        f"PRESENTATION NOT BUILT for brief {delivery.brief_id}.{extra}\n"
        f"/deliver {delivery.brief_id} to try again"
    )
