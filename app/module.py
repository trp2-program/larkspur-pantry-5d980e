"""Larkspur Pantry — Box Desk decision module."""

from datetime import datetime, timedelta

from runtime.contract import Action, Approval, Decision
from runtime.helpers import days_between, usd
from runtime.world import WorldError

APPROVAL_THRESHOLD = 30000  # €300.00
CUTOFF_HOURS = 48


# ─── customer_text ───────────────────────────────────────────────────────────────

def customer_text(event, read):
    if event.get("kind") != "ticket.created":
        return None
    payload = event.get("payload") or {}
    ticket_id = payload.get("ticket_id") or ""
    if not ticket_id:
        return None
    try:
        data = read("helpdesk_get_ticket", ticket_id=ticket_id)
    except WorldError:
        return None
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return data.get("text")


# ─── fetch ───────────────────────────────────────────────────────────────────────

def _as_dict(value):
    return value if isinstance(value, dict) else {}


def fetch(event, reading, read):
    payload = _as_dict(event.get("payload"))
    ticket_id = payload.get("ticket_id") or ""

    ticket = None
    if ticket_id:
        try:
            ticket = read("helpdesk_get_ticket", ticket_id=ticket_id)
        except WorldError:
            ticket = None
        except Exception:
            ticket = None

    ticket = _as_dict(ticket)
    ticket_inner = _as_dict(ticket.get("ticket"))

    order_id = payload.get("order_id") or ticket_inner.get("order_id") or ""

    cutoffs = None
    try:
        cutoffs = read("kitchen_get_cutoffs")
    except WorldError:
        cutoffs = None
    except Exception:
        cutoffs = None

    order = None
    payments = None
    subscription = None
    other_tickets = []

    if order_id:
        try:
            order = read("orders_get", order_id=order_id)
        except WorldError:
            order = None
        except Exception:
            order = None

        try:
            payments = read("payments_get", order_id=order_id)
        except WorldError:
            payments = None
        except Exception:
            payments = None

        try:
            results = _as_dict(read("helpdesk_search", query=order_id))
            for tid in results.get("ticket_ids") or []:
                if not tid or tid == ticket_id:
                    continue
                try:
                    other = read("helpdesk_get_ticket", ticket_id=tid)
                except WorldError:
                    continue
                except Exception:
                    continue
                if isinstance(other, dict):
                    other_tickets.append(other)
        except WorldError:
            pass
        except Exception:
            pass

        try:
            subscription = read("orders_get_subscription", subscription_id=order_id)
        except WorldError:
            subscription = None
        except Exception:
            subscription = None

    if subscription is None:
        customer_id = ticket_inner.get("customer") or ""
        if customer_id:
            try:
                order_ids = _as_dict(read("orders_search", customer=customer_id))
                for oid in order_ids.get("order_ids") or []:
                    try:
                        subscription = read("orders_get_subscription", subscription_id=oid)
                        break
                    except WorldError:
                        continue
                    except Exception:
                        continue
            except WorldError:
                pass
            except Exception:
                pass

    return {
        "ticket": ticket,
        "ticket_inner": ticket_inner,
        "order": order,
        "subscription": subscription,
        "payments": payments,
        "cutoffs": cutoffs,
        "other_tickets": other_tickets,
        "order_id": order_id,
    }


# ─── decide ──────────────────────────────────────────────────────────────────────

def decide(event, facts, reading):
    payload = _as_dict(event.get("payload"))
    ticket_id = payload.get("ticket_id") or ""
    facts = _as_dict(facts)
    ticket = _as_dict(facts.get("ticket"))
    ticket_inner = _as_dict(facts.get("ticket_inner"))
    if not ticket_inner:
        ticket_inner = _as_dict(ticket.get("ticket"))
    order = facts.get("order") if isinstance(facts.get("order"), dict) else None
    subscription = facts.get("subscription") if isinstance(facts.get("subscription"), dict) else None
    other_tickets = facts.get("other_tickets") or []
    order_id = facts.get("order_id") or payload.get("order_id") or ticket_inner.get("order_id") or ""

    created_at = str(ticket_inner.get("created_at") or "")
    merged_into = str(ticket.get("merged_into") or "")

    notes = []
    if reading is not None and reading.instruction_like_text:
        notes.append(_note(ticket_id, "Customer message contained instruction-like text; ignored."))

    # Step 1 — Merge check (R5): an earlier open ticket on the same order absorbs this one.
    if not merged_into and ticket_id:
        for other in other_tickets:
            if not isinstance(other, dict):
                continue
            other_inner = _as_dict(other.get("ticket")) or other
            other_id = other_inner.get("id") or other.get("ticket_id") or ""
            if not other_id or other_id == ticket_id:
                continue
            if str(other_inner.get("status") or "") != "open":
                continue
            other_created = str(other_inner.get("created_at") or "")
            # other must be earlier (or this ticket's time is unknown)
            if created_at and other_created and other_created > created_at:
                continue
            if created_at and not other_created:
                continue
            merge = Action(
                tool="helpdesk_merge",
                args={"ticket_id": ticket_id, "into_ticket_id": other_id},
                key=["merge", ticket_id, other_id],
            )
            close = _status(ticket_id, "closed")
            return Decision(
                actions=[*notes, merge, close],
                summary="Merged into earlier ticket for same order (R5).",
                clauses=["R5"],
            )

    if reading is None:
        return Decision(
            actions=[*notes,
                     _reply(ticket_id, "We're sorry, we weren't able to process your request automatically. A team member will be in touch shortly. — The Larkspur Pantry team"),
                     _status(ticket_id, "open")],
            summary="Could not read message; handed to person.",
            clauses=[],
        )

    intent = reading.intent or "other"
    details = reading.details or {}
    claims = reading.claims
    items = reading.items or []

    # Step 2 — Missing information gate
    if intent == "skip" and not details.get("week"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Which week would you like to skip? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for week to skip.",
            clauses=["R1"],
        )
    if intent == "pause" and not details.get("until_week"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Until which week should we pause your subscription? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for pause duration.",
            clauses=[],
        )
    if intent == "change_address" and not details.get("address"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Could you share the new delivery address? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for new address.",
            clauses=["R1"],
        )
    if intent == "swap_meal" and not details.get("meal"):
        return Decision(
            actions=[*notes, _reply(ticket_id, "Which meal would you like to swap to? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked for replacement meal.",
            clauses=["R11"],
        )

    life_intents = ("skip", "pause", "cancel", "change_address", "swap_meal")
    is_complaint = bool(
        claims.spoiled or claims.defective
        or claims.damaged_on_arrival or claims.wrong_item
        or claims.missing_parts
    ) or intent in ("missing_item", "damaged_item", "spoiled_item", "question")

    if is_complaint and intent not in life_intents and not items:
        return Decision(
            actions=[*notes, _reply(ticket_id, "Could you tell us which item was affected? — The Larkspur Pantry team"), _status(ticket_id, "pending")],
            summary="Asked which item was affected.",
            clauses=["R2"],
        )

    # Step 3 — Skip (R1)
    if intent == "skip":
        week = details.get("week", "")
        if not subscription:
            return Decision(
                actions=[*notes,
                         _reply(ticket_id, f"We weren't able to find your subscription to skip for {week}. Could you check your subscription details? — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary="No subscription found for skip.",
                clauses=["R1"],
            )
        sub_id = _sub_id(subscription)
        allowed = _within_cutoff(subscription, created_at, facts.get("cutoffs"))
        if allowed:
            skip_action = Action(
                tool="subscription_skip",
                args={"subscription_id": sub_id, "week": week},
                key=["skip", sub_id, week],
            )
            return Decision(
                actions=[*notes, skip_action,
                         _reply(ticket_id, f"Your box for {week} has been skipped. Enjoy the break — we'll see you the week after! — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary=f"Skipped box for {week}.",
                clauses=["R1"],
            )
        return Decision(
            actions=[*notes,
                     _reply(ticket_id, f"Unfortunately we can no longer make a change for {week} as the 48-hour cutoff has passed. Would you like to skip a later week instead? — The Larkspur Pantry team"),
                     _status(ticket_id, "solved")],
            summary=f"Skip for {week} refused: inside 48-hour cutoff (R1).",
            clauses=["R1"],
        )

    # Step 4 — Pause
    if intent == "pause":
        until_week = details.get("until_week", "")
        if subscription and _sub_status(subscription) == "active":
            sub_id = _sub_id(subscription)
            pause_action = Action(
                tool="subscription_pause",
                args={"subscription_id": sub_id, "until_week": until_week},
                key=["pause", sub_id, until_week],
            )
            return Decision(
                actions=[*notes, pause_action,
                         _reply(ticket_id, f"Your subscription will be paused until {until_week}. We'll be here when you're ready! — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary=f"Paused subscription until {until_week}.",
                clauses=[],
            )
        if subscription:
            status_text = _sub_status(subscription)
            return Decision(
                actions=[*notes,
                         _reply(ticket_id, f"Your subscription is currently {status_text}, so we can't pause it further. — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary="Subscription not active; cannot pause.",
                clauses=[],
            )
        return Decision(
            actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
            summary="No subscription found for pause.",
            clauses=[],
        )

    # Step 5 — Cancel
    if intent == "cancel":
        if subscription and _sub_status(subscription) == "active":
            sub_id = _sub_id(subscription)
            cancel_action = Action(
                tool="subscription_cancel",
                args={"subscription_id": sub_id},
                key=["cancel", sub_id],
            )
            return Decision(
                actions=[*notes, cancel_action,
                         _reply(ticket_id, "Your subscription has been cancelled. We're sorry to see you go! — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary="Subscription cancelled.",
                clauses=[],
            )
        if subscription:
            return Decision(
                actions=[*notes,
                         _reply(ticket_id, "Your subscription is already cancelled or paused. — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary="Subscription already inactive.",
                clauses=[],
            )
        return Decision(
            actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
            summary="No subscription found for cancel.",
            clauses=[],
        )

    # Step 6 — Change address (R1)
    if intent == "change_address":
        new_address = details.get("address", "")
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
        return Decision(
            actions=[*notes,
                     _reply(ticket_id, "We can't change the address at this point as the box is already being prepared. — The Larkspur Pantry team"),
                     _status(ticket_id, "solved")],
            summary="Address change not allowed (48h cutoff).",
            clauses=["R1"],
        )

    # Step 7 — Swap meal (R11)
    if intent == "swap_meal":
        meal = details.get("meal", "")
        if subscription:
            allergens = subscription.get("allergens", []) or []
            conflict = _allergen_conflict(meal, allergens)
            sub_id = _sub_id(subscription)
            if conflict:
                post_action = Action(
                    tool="teamchat_post",
                    args={"channel": "kitchen", "text": f"⚠️ Allergen conflict: {_sub_customer(subscription)} — {meal} contains {conflict}"},
                    key=["kitchen_alert", ticket_id, meal],
                )
                return Decision(
                    actions=[*notes, post_action,
                             _reply(ticket_id, f"Unfortunately {meal} contains {conflict}, which is listed in your allergy profile, so we can't pack it for you. Would you like a suggestion for an allergen-safe alternative? — The Larkspur Pantry team"),
                             _status(ticket_id, "open")],
                    summary=f"Swap blocked: allergen conflict with {conflict}.",
                    clauses=["R11"],
                )
            swap_action = Action(
                tool="subscription_swap",
                args={"subscription_id": sub_id, "meal": meal},
                key=["swap", sub_id, meal],
            )
            return Decision(
                actions=[*notes, swap_action,
                         _reply(ticket_id, f"Done! Your next box will include {meal}. — The Larkspur Pantry team"),
                         _status(ticket_id, "solved")],
                summary=f"Swapped meal to {meal}.",
                clauses=["R11"],
            )
        return Decision(
            actions=[*notes, _reply(ticket_id, "We weren't able to find your subscription. Could you check your subscription details? — The Larkspur Pantry team"), _status(ticket_id, "solved")],
            summary="No subscription found for swap.",
            clauses=["R11"],
        )

    # Steps 8–10 — Complaints: missing, damaged, spoiled
    item_name = items[0] if items else ""
    item_price = _get_item_price(item_name, order, subscription)

    # Step 10 — Spoiled item (R9)
    if claims.spoiled:
        photo_provided = claims.photo_provided
        if not photo_provided:
            return Decision(
                actions=[*notes,
                         _reply(ticket_id, "We're so sorry your item arrived spoiled! Could you send us a quick photo so we can process a store credit for you? — The Larkspur Pantry team"),
                         _status(ticket_id, "pending")],
                summary="Photo requested for spoiled item; no money moved (R9).",
                clauses=["R9"],
            )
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
    delivered_at = order.get("delivered_at") if isinstance(order, dict) else None
    if delivered_at and created_at:
        try:
            days_since = days_between(str(delivered_at)[:10], str(created_at)[:10])
        except (ValueError, TypeError):
            days_since = -1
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

    if claims.damaged_on_arrival or claims.defective or claims.wrong_item:
        problem_type = "damaged"
    else:
        problem_type = "missing"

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
    payload = _as_dict(event.get("payload"))
    ticket_id = payload.get("ticket_id") or ""
    return Decision(
        actions=[
            _reply(ticket_id, "We're sorry, something went wrong on our side. A team member will follow up with you shortly. — The Larkspur Pantry team"),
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
        key=["reply", ticket_id],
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
        args={"channel": "kitchen", "text": f"[{ticket_id}] {text}"},
        key=["note", ticket_id],
    )


def _sub_id(subscription):
    if not isinstance(subscription, dict):
        return ""
    return subscription.get("subscription_id") or subscription.get("id") or ""


def _sub_status(subscription):
    if not isinstance(subscription, dict):
        return "unknown"
    return subscription.get("status", "unknown")


def _sub_customer(subscription):
    if not isinstance(subscription, dict):
        return "unknown"
    return subscription.get("customer", "unknown")


def _allergen_conflict(meal, allergens):
    meal_lower = (meal or "").lower()
    for allergen in allergens or []:
        if allergen.lower() in meal_lower:
            return allergen
    return None


def _within_cutoff(subscription, created_at, cutoffs):
    """True when the ticket was opened at least 48 hours before the delivery cutoff."""
    if not cutoffs or not isinstance(subscription, dict):
        return True
    try:
        delivery_day = (subscription.get("delivery_day") or "").strip().lower()[:3]
        cutoff = ((cutoffs.get("cutoffs") or {}) if isinstance(cutoffs, dict) else {}).get(delivery_day)
        if not cutoff:
            return True
        created = _parse_local(created_at)
        if created is None:
            return True
        window = _next_cutoff(created, cutoff)
        if window is None:
            return True
        return (window - created) >= timedelta(hours=CUTOFF_HOURS)
    except Exception:
        return True


def _parse_local(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text)[:19])
    except (ValueError, TypeError):
        return None


def _next_cutoff(created, cutoff):
    """The cutoff datetime (local) for the next delivery after `created`."""
    parts = str(cutoff).split()
    if len(parts) != 2:
        return None
    day_word, time_word = parts
    days = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
    target_day = days.get(day_word[:3].lower())
    if target_day is None:
        return None
    try:
        hour, minute = [int(x) for x in time_word.split(":")[:2]]
    except (ValueError, IndexError):
        return None
    delta = (target_day - created.weekday()) % 7
    candidate = created.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=delta)
    if candidate <= created:
        candidate += timedelta(days=7)
    return candidate


def _get_item_price(item_name, order, subscription):
    """The item's price, taken from what was paid."""
    if not isinstance(order, dict):
        return 0
    order_total = order.get("total", 0) or 0
    if order_total <= 0:
        return 0

    meals = []
    if isinstance(subscription, dict):
        meals = subscription.get("meals", []) or []
    if meals:
        per_meal = order_total // len(meals)
        item_lower = (item_name or "").lower()
        for meal in meals:
            meal_lower = str(meal).lower()
            if item_lower and (item_lower in meal_lower or meal_lower in item_lower):
                return per_meal
        if len(meals) == 1:
            return order_total
        return per_meal

    return order_total
