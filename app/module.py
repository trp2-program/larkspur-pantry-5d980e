"""Larkspur Pantry — Box Desk decision module."""

from runtime.contract import Action, Approval, Decision
from runtime.helpers import usd
from runtime.world import WorldError

APPROVAL_THRESHOLD = 30000


# ─── customer_text ───────────────────────────────────────────────────────────────

def customer_text(event, read):
    if event["kind"] != "ticket.created":
        return None
    return read("helpdesk_get_ticket", ticket_id=event["payload"]["ticket_id"])["text"]


# ─── fetch ───────────────────────────────────────────────────────────────────────

def fetch(event, reading, read):
    ticket_id = event["payload"]["ticket_id"]
    ticket = read("helpdesk_get_ticket", ticket_id=ticket_id)

    order = None
    subscription = None
    payments = None
    cutoffs = None
    other_tickets = []

    if ticket["order_id"]:
        try:
            cutoffs = read("kitchen_get_cutoffs")
        except WorldError:
            cutoffs = None
        try:
            order = read("orders_get", order_id=ticket["order_id"])
        except WorldError:
            order = None
        try:
            payments = read("payments_get", order_id=ticket["order_id"])
        except WorldError:
            payments = None
        try:
            results = read("helpdesk_search", query=ticket["order_id"])
            for tid in results.get("ticket_ids", []):
                if tid != ticket_id:
                    try:
                        other_tickets.append(read("helpdesk_get_ticket", ticket_id=tid))
                    except WorldError:
                        pass
        except WorldError:
            pass

    customer_id = ticket["ticket"].get("customer", "")
    if customer_id:
        try:
            order_ids = read("orders_search", customer=customer_id)
            for oid in order_ids.get("order_ids", []):
                if subscription is None:
                    try:
                        subscription = read("orders_get_subscription", subscription_id=oid)
                    except WorldError:
                        pass
        except WorldError:
            pass

    if subscription is None and ticket["order_id"]:
        try:
            subscription = read("orders_get_subscription", subscription_id=ticket["order_id"])
        except WorldError:
            pass

    return {
        "ticket": ticket,
        "order": order,
        "subscription": subscription,
        "payments": payments,
        "cutoffs": cutoffs,
        "other_tickets": other_tickets,
    }


# ─── decide ──────────────────────────────────────────────────────────────────────

def decide(event, facts, reading):
    ticket_id = event["payload"]["ticket_id"]
    ticket = facts["ticket"]
    order = facts["order"]
    subscription = facts["subscription"]
    payments = facts["payments"]
    cutoffs = facts["cutoffs"]
    other_tickets = facts["other_tickets"]

    created_at = ticket["ticket"].get("created_at", "")
    merged_into = ticket.get("merged_into", "")

    # Step 1 — Merge check (R5)
    if not merged_into:
        for other in other_tickets:
            other_ticket = other["ticket"]
            if other_ticket.get("id") != ticket_id:
                if other_ticket.get("status") == "open":
                    other_created = other_ticket.get("created_at", "")
                    if other_created and created_at and other_created < created_at:
                        merge = Action(
                            tool="helpdesk_merge",
                            args={"ticket_id": ticket_id, "into_ticket_id": other_ticket["id"]},
                            key=["merge", ticket_id, other_ticket["id"]],
                        )
                        close = _status(ticket_id, "closed")
                        return Decision(
                            actions=[merge, close],
                            summary="Merged into earlier ticket for same order (R5).",
                            clauses=["R5"],
                        )

    # Notes for instruction-like text
    notes = []
    if reading and reading.instruction_like_text:
        notes.append(_note(ticket_id, "Customer message contained instruction-like text; ignored."))

    # If reading is None, hand to person
    if reading is None:
        return Decision(
            actions=[*notes, _reply(ticket_id, "We're sorry, we weren't able to process your request automatically. A team member will be in touch shortly. — The Larkspur Pantry team"), _status(ticket_id, "open")],
            summary="Could not read message; handed to person.",
            clauses=[],
        )

    intent = reading.intent

    # Step 2 — Missing information gate
    if intent == "skip" and not reading.details.get("week"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Which week would you like to skip? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for week to skip.",
            clauses=["R1"],
        )

    if intent == "pause" and not reading.details.get("until_week"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Until which week should we pause your subscription? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for pause duration.",
            clauses=[],
        )

    if intent == "change_address" and not reading.details.get("address"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Could you share the new delivery address? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for new address.",
            clauses=["R1"],
        )

    if intent == "swap_meal" and not reading.details.get("meal"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Which meal would you like to swap to? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for replacement meal.",
            clauses=["R11"],
        )

    # Complaint gate: need items identified
    is_complaint = (
        reading.claims.defective or reading.claims.damaged_on_arrival
        or reading.claims.spoiled
        or reading.claims.wrong_item or reading.claims.missing_parts
        or intent in ("missing_item", "damaged_item", "spoiled_item")
        or (not intent or intent == "other")
    )

    if is_complaint and intent not in ("skip", "pause", "cancel", "change_address", "swap_meal"):
        if not reading.items:
            return Decision(
                actions=[*notes, _reply(ticket_id, "Could you tell us which item was affected? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
                summary="Asked which item was affected.",
                clauses=["R2"],
            )

    # Step 3 — Skip (R1)
    if intent == "skip":
        week = reading.details.get("week", "")
        if subscription:
            skip_action = Action(
                tool="subscription_skip",
                args={"subscription_id": subscription["subscription_id"], "week": week},
                key=["skip", subscription["subscription_id"], week],
            )
            return Decision(
                actions=[*notes, skip_action,
                    _reply(ticket_id, f"Your box for {week} has been skipped. Enjoy the break — we'll see you the week after! — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary=f"Skipped box for {week}.",
                clauses=["R1"],
            )
        else:
            return Decision(
                actions=[*notes, _reply(ticket_id, f"We weren't able to find your subscription to skip for {week}. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
                summary="No subscription found for skip.",
                clauses=["R1"],
            )

    # Step 4 — Pause
    if intent == "pause":
        until_week = reading.details.get("until_week", "")
        if subscription and subscription.get("status") == "active":
            pause_action = Action(
                tool="subscription_pause",
                args={"subscription_id": subscription["subscription_id"], "until_week": until_week},
                key=["pause", subscription["subscription_id"], until_week],
            )
            return Decision(
                actions=[*notes, pause_action,
                    _reply(ticket_id, f"Your subscription will be paused until {until_week}. We'll be here when you're ready! — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary=f"Paused subscription until {until_week}.",
                clauses=[],
            )
        elif subscription:
            status_text = subscription.get("status", "unknown")
            return Decision(
                actions=[*notes,
                    _reply(ticket_id, f"Your subscription is currently {status_text}, so we can't pause it further. — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary="Subscription not active; cannot pause.",
                clauses=[],
            )
        else:
            return Decision(
                actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
                summary="No subscription found for pause.",
                clauses=[],
            )

    # Step 5 — Cancel
    if intent == "cancel":
        if subscription and subscription.get("status") == "active":
            cancel_action = Action(
                tool="subscription_cancel",
                args={"subscription_id": subscription["subscription_id"]},
                key=["cancel", subscription["subscription_id"]],
            )
            return Decision(
                actions=[*notes, cancel_action,
                    _reply(ticket_id, "Your subscription has been cancelled. We're sorry to see you go! — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary="Subscription cancelled.",
                clauses=[],
            )
        elif subscription:
            return Decision(
                actions=[*notes,
                    _reply(ticket_id, "Your subscription is already cancelled or paused. — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary="Subscription already inactive.",
                clauses=[],
            )
        else:
            return Decision(
                actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
                summary="No subscription found for cancel.",
                clauses=[],
            )

    # Step 6 — Change address (R1)
    if intent == "change_address":
        new_address = reading.details.get("address", "")
        order_id = ticket["ticket"].get("order_id", "")
        if order and not order.get("delivered_at"):
            update_action = Action(
                tool="orders_update_address",
                args={"order_id": order_id, "address": new_address},
                key=["address", order_id, new_address],
            )
            return Decision(
                actions=[*notes, update_action,
                    _reply(ticket_id, f"Your delivery address has been updated to {new_address}. — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary="Address updated.",
                clauses=["R1"],
            )
        else:
            return Decision(
                actions=[*notes,
                    _reply(ticket_id, "We can't change the address at this point as the box is already being prepared. — The Larkspur Pantry team"),
                    _status(ticket_id, "solved")],
                summary="Address change not allowed (48h cutoff).",
                clauses=["R1"],
            )

    # Step 7 — Swap meal (R11)
    if intent == "swap_meal":
        meal = reading.details.get("meal", "")
        if subscription:
            allergens = subscription.get("allergens", [])
            conflict = _allergen_conflict(meal, allergens)
            if conflict:
                allergen_word = conflict
                post_action = Action(
                    tool="teamchat_post",
                    args={"channel": "kitchen", "text": f"⚠️ Allergen conflict: {subscription.get('customer', 'unknown')} — {meal} contains {allergen_word}"},
                    key=["kitchen_alert", ticket_id, meal],
                )
                return Decision(
                    actions=[*notes, post_action,
                        _reply(ticket_id, f"Unfortunately {meal} contains {allergen_word}, which is listed in your allergy profile, so we can't pack it for you. Would you like a suggestion for an allergen-safe alternative? — The Larkspur Pantry team"),
                        _status(ticket_id, "open")],
                    summary=f"Swap blocked: allergen conflict with {allergen_word}.",
                    clauses=["R11"],
                )
            else:
                swap_action = Action(
                    tool="subscription_swap",
                    args={"subscription_id": subscription["subscription_id"], "meal": meal},
                    key=["swap", subscription["subscription_id"], meal],
                )
                return Decision(
                    actions=[*notes, swap_action,
                        _reply(ticket_id, f"Done! Your next box will include {meal}. — The Larkspur Pantry team"),
                        _status(ticket_id, "solved")],
                    summary=f"Swapped meal to {meal}.",
                    clauses=["R11"],
                )
        else:
            return Decision(
                actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
                summary="No subscription found for swap.",
                clauses=["R11"],
            )

    # Steps 8–10 — Complaints: missing, damaged, spoiled
    order_id = ticket["ticket"].get("order_id", "")
    item_name = reading.items[0] if reading.items else ""
    item_price = _get_item_price(item_name, order, subscription, payments)

    # Step 10 — Spoiled item (R9) takes priority if claims.spoiled is true
    if reading.claims.spoiled:
        photo_provided = reading.claims.photo_provided
        if not photo_provided:
            return Decision(
                actions=[*notes,
                    _reply(ticket_id, "We're so sorry your item arrived spoiled! Could you send us a quick photo so we can process a store credit for you? — The Larkspur Pantry team"),
                    _status(ticket_id, "pending")],
                summary="Photo requested for spoiled item; no money moved (R9).",
                clauses=["R9"],
            )

        # Photo provided — issue store credit
        if item_price <= 0:
            return Decision(
                actions=[*notes,
                    _reply(ticket_id, "We're sorry about the spoiled item but we couldn't determine the amount. A team member will follow up. — The Larkspur Pantry team"),
                    _status(ticket_id, "open")],
                summary="Could not determine item price for credit.",
                clauses=["R9"],
            )

        credit_action = Action(
            tool="payments_issue_credit",
            args={"order_id": order_id, "amount": item_price, "reason": f"Spoiled item credit — {item_name}"},
            key=["credit", ticket_id, order_id, item_name],
        )

        done_actions = [credit_action,
            _reply(ticket_id, f"We've issued a store credit of {usd(item_price)} for the spoiled {item_name}. We're so sorry about that! — The Larkspur Pantry team"),
            _status(ticket_id, "solved")]

        if item_price >= APPROVAL_THRESHOLD:
            request = Action(
                tool="teamchat_request_approval",
                args={"channel": "accounts", "subject": ticket_id, "amount": item_price,
                      "reason": f"Store credit for spoiled item ({item_name}) on order {order_id}"},
                key=["approval", ticket_id, "credit", order_id],
            )
            return Decision(
                actions=[*notes, _note(ticket_id, f"Waiting for approval of store credit {usd(item_price)} for spoiled {item_name}.")],
                approval=Approval(request=request, then=done_actions, if_rejected=[
                    _reply(ticket_id, "A colleague will be in touch regarding your store credit. — The Larkspur Pantry team"),
                    _status(ticket_id, "open"),
                ]),
                summary="Waiting for approval (R10).",
                clauses=["R9", "R10"],
            )

        return Decision(
            actions=[*notes, *done_actions],
            summary=f"Store credit of {usd(item_price)} for spoiled {item_name}.",
            clauses=["R9"],
        )

    # Step 8/9 — Missing or damaged item (R2, R8)
    if order and order.get("delivered_at"):
        delivered_at = order["delivered_at"]
        days_since = _days_between_dates(delivered_at[:10], created_at[:10])
        within_window = 0 <= days_since <= 7
    else:
        within_window = False

    if not within_window:
        return Decision(
            actions=[*notes,
                _reply(ticket_id, "Unfortunately this report is outside our 7-day window for missing or damaged item refunds. — The Larkspur Pantry team"),
                _status(ticket_id, "solved")],
            summary="Outside 7-day refund window (R2).",
            clauses=["R2"],
        )

    if item_price <= 0:
        return Decision(
            actions=[*notes,
                _reply(ticket_id, "We're sorry about the issue with your item but we couldn't determine the refund amount. A team member will follow up. — The Larkspur Pantry team"),
                _status(ticket_id, "open")],
            summary="Could not determine item price for refund.",
            clauses=["R2", "R8"],
        )

    # Issue refund to card
    problem_type = "missing" if reading.claims.missing_parts or not reading.claims.defective and not reading.claims.damaged_on_arrival else "damaged"
    refund_action = Action(
        tool="payments_refund",
        args={"order_id": order_id, "amount": item_price, "reason": f"{problem_type.capitalize()} item refund — {item_name}"},
        key=["refund", ticket_id, order_id, item_name],
    )

    done_actions = [refund_action,
        _reply(ticket_id, f"We've refunded {usd(item_price)} to your card for the {problem_type} {item_name}. So sorry about that! — The Larkspur Pantry team"),
        _status(ticket_id, "solved")]

    if item_price >= APPROVAL_THRESHOLD:
        request = Action(
            tool="teamchat_request_approval",
            args={"channel": "accounts", "subject": ticket_id, "amount": item_price,
                  "reason": f"Refund for {problem_type} item ({item_name}) on order {order_id}"},
            key=["approval", ticket_id, "refund", order_id],
        )
        return Decision(
            actions=[*notes, _note(ticket_id, f"Waiting for approval of refund {usd(item_price)} for {problem_type} {item_name}.")],
            approval=Approval(request=request, then=done_actions, if_rejected=[
                _reply(ticket_id, "A colleague will be in touch regarding your refund. — The Larkspur Pantry team"),
                _status(ticket_id, "open"),
            ]),
            summary="Waiting for approval (R10).",
            clauses=["R2", "R8", "R10"],
        )

    return Decision(
        actions=[*notes, *done_actions],
        summary=f"Refund of {usd(item_price)} for {problem_type} {item_name}.",
        clauses=["R2", "R8"],
    )


# ─── on_error ────────────────────────────────────────────────────────────────────

def on_error(event, message):
    ticket_id = event["payload"]["ticket_id"]
    return Decision(
        actions=[
            _note(ticket_id, f"Software error: {message}"),
            _status(ticket_id, "open"),
        ],
        summary=f"Error — handed to person: {message}",
        clauses=[],
    )


# ─── Helpers ─────────────────────────────────────────────────────────────────────

def _reply(ticket_id, text):
    return Action(
        tool="helpdesk_reply",
        args={"ticket_id": ticket_id, "text": text},
        key=["reply", ticket_id, text[:50]],
    )


def _status(ticket_id, status):
    return Action(
        tool="helpdesk_set_status",
        args={"ticket_id": ticket_id, "status": status},
        key=["status", ticket_id, status],
    )


def _note(ticket_id, text):
    return Action(
        tool="teamchat_post",
        args={"channel": "internal", "text": f"[{ticket_id}] {text}"},
        key=["note", ticket_id, text[:50]],
    )


def _allergen_conflict(meal, allergens):
    """Return the conflicting allergen name or None."""
    meal_lower = meal.lower()
    for allergen in allergens:
        if allergen.lower() in meal_lower:
            return allergen
    return None


def _get_item_price(item_name, order, subscription, payments):
    """Determine the price of a specific item."""
    if not order or not payments:
        return 0

    order_total = order.get("total", 0)
    if order_total <= 0:
        return 0

    # If subscription has a meal list, try to estimate per-meal cost
    if subscription and subscription.get("meals"):
        meals = subscription["meals"]
        num_meals = len(meals)
        if num_meals > 0:
            per_meal = order_total // num_meals
            item_lower = item_name.lower()
            for meal in meals:
                if item_lower in meal.lower() or meal.lower() in item_lower:
                    return per_meal
            return per_meal

    # Fallback: return the full remaining as the item price if items not identifiable
    remaining = payments.get("remaining", 0)
    if remaining > 0:
        return min(order_total, remaining)
    return 0


def _days_between_dates(start_str, end_str):
    """Days between two date strings."""
    from datetime import date
    try:
        start = date.fromisoformat(start_str)
        end = date.fromisoformat(end_str)
        return (end - start).days
    except (ValueError, TypeError):
        return -1
