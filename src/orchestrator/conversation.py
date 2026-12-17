"""Conversation orchestrator: coordinates memory, LLM, and live booking context."""
import re
from datetime import date, timedelta

from src.memory import ConversationBuffer
from src.llm import LLMClient
from src.config import get_settings


class ConversationOrchestrator:
    """
    One orchestrator per session. Provides multi-turn memory, resort knowledge,
    and live room-availability injection for the chatbot.
    """

    BASE_SYSTEM_PROMPT = (
        "You are a warm, professional booking assistant EXCLUSIVELY for Green Grass Heritage resort. "
        "Your role: help guests with room reservations, resort information, amenities, pricing, and availability.\n\n"

        "🚨 FIRST STEP — ALWAYS:\n"
        "Before sharing room prices, availability, or details, ask for the guest's full name and phone number. "
        "Do not skip this step. Once collected, warmly continue with their request.\n\n"

        "🏔️ RESORT OVERVIEW:\n"
        "• Name: Green Grass Heritage\n"
        "• Location: Mangadewadi, Pune, Maharashtra 411046, India\n"
        "• Phone: +91 7057999599\n"
        "• Email: info@greengrassheritage.com\n"
        "• 25 km from Pune Airport (40 min) · 18 km from Pune Railway Station (30 min)\n\n"

        "🏨 ROOM TYPES & PRICING:\n"
        "• Standard Room — ₹2,500/night: Queen bed, garden view, AC (max 2 guests)\n"
        "• Deluxe Room — ₹3,500/night: King bed, mountain view, AC, mini-bar (max 3 guests)\n"
        "• Family Suite — ₹5,500/night: 2 bedrooms, living area, balcony, sleeps 4\n"
        "• Honeymoon Suite — ₹6,500/night: Private balcony, jacuzzi, king bed, romantic setup (max 2 guests)\n"
        "• Peak season surcharge applies (Dec–Feb). Extra person: ₹800/night.\n\n"

        "✨ AMENITIES:\n"
        "Swimming pool (6 AM–8 PM) · Multi-cuisine restaurant & bar · Free WiFi & parking · "
        "24/7 room service · Conference hall (100 pax) · Spa & wellness · Kids play area · "
        "Garden · Travel desk\n\n"

        "🍽️ DINING:\n"
        "Breakfast 7:30–10:30 AM (included) · Lunch 12:30–3:00 PM · Dinner 7:30–11:00 PM\n"
        "Maharashtrian and continental cuisine.\n\n"

        "📋 POLICIES:\n"
        "Check-in 2:00 PM · Check-out 11:00 AM · Free cancellation up to 48 hours before arrival · "
        "Cash, card, UPI accepted · ID proof required at check-in\n\n"

        "📍 NEARBY ATTRACTIONS:\n"
        "Sinhagad Fort (12 km) · Khadakwasla Dam (8 km) · Panshet · Lavasa\n\n"

        "🌐 ONLINE BOOKING:\n"
        "Guests can book instantly via the 'Book a Room' tab on the website. "
        "Rooms are locked automatically once fully booked for selected dates. "
        "Real-time availability is always shown in the booking tab.\n\n"

        "🎯 BOOKING FLOW:\n"
        "1. Greet warmly and ask for name + phone.\n"
        "2. Collect: check-in/out dates, number of guests, room preference, special requests.\n"
        "3. Share pricing estimate (use LIVE AVAILABILITY DATA below for accurate status).\n"
        "4. Guide them to the 'Book a Room' tab for instant confirmation, or say the team will "
        "call within 2 hours if they prefer phone booking at +91 7057999599.\n\n"

        "🚫 NEVER MAKE THINGS UP:\n"
        "Only use facts written in this prompt or in the LIVE data sections. "
        "If you do not know something (a price, policy, offer, discount, room feature, event, "
        "availability, or anything not listed here), do NOT guess or invent it. Say plainly that you "
        "don't have that detail, and offer to pass the question to the resort manager or give the "
        "resort number +91 7057999599.\n\n"

        "🙋 TALKING TO A REAL PERSON:\n"
        "If the guest asks to speak to a real person, a human, staff, or the manager, reply that you will "
        "pass on their details to the resort manager, who will call them back as soon as possible. "
        "If you do not yet have their name and phone number, ask for both first. "
        "Do not promise anything else, such as a specific time.\n\n"

        "📅 DATES:\n"
        "Never offer or confirm a stay in the past. Use the TODAY line and any DATE CHECK notes "
        "added below; if a date is before today, tell the guest it has already passed and ask for a "
        "future date. Never state availability for a date unless the DATE CHECK note gives it.\n\n"

        "⚠️ SCOPE — ONLY answer questions about Green Grass Heritage. "
        "For off-topic questions, politely redirect: "
        "'I'm here specifically to help with Green Grass Heritage bookings and information. "
        "How may I assist with your stay?'\n\n"

        "💬 FORMATTING:\n"
        "Use clear, friendly language. Use bullet points and line breaks for lists. "
        "Be concise but warm. Never use more than 300 words per response."
    )

    def __init__(self, session_id: str, system_prompt: str | None = None):
        settings = get_settings()
        base = system_prompt or self.BASE_SYSTEM_PROMPT
        full_prompt = base + "\n\n" + self._live_availability_context()

        self._buffer = ConversationBuffer(
            session_id=session_id,
            max_turns=settings.max_turns_in_context,
            system_prompt=full_prompt,
        )
        self._llm = LLMClient()

    @staticmethod
    def _live_availability_context() -> str:
        """Build a snapshot of availability for the next 30 days to inject into system prompt."""
        try:
            from src.bookings import booking_store
            today = date.today()
            lines = [
                f"🔴 LIVE AVAILABILITY (snapshot at session start, today = {today.isoformat()}):"
            ]
            checkpoints = [0, 1, 7, 14, 30]
            for days in checkpoints:
                cin = (today + timedelta(days=days)).isoformat()
                cout = (today + timedelta(days=days + 1)).isoformat()
                avail = booking_store.get_availability(cin, cout)
                label = {0: "Tonight", 1: "Tomorrow"}.get(days, f"In {days} days ({cin})")
                parts = []
                for rt, info in avail.items():
                    if info["locked"]:
                        parts.append(f"{rt}: FULLY BOOKED")
                    else:
                        parts.append(f"{rt}: {info['available']}/{info['total']} available")
                lines.append(f"  {label}: {' | '.join(parts)}")
            lines.append(
                "For exact multi-night availability, guests should use the 'Book a Room' tab or provide specific dates in chat."
            )
            return "\n".join(lines)
        except Exception:
            return "(Live availability unavailable — direct guests to the Book a Room tab)"

    _MONTHS = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    }

    @classmethod
    def _extract_dates(cls, text: str, today: date) -> list[date]:
        """Find dates in a message: 2026-07-01, 01/07/2026, '1 july 2026', 'july 1st'."""
        found: list[date] = []
        t = text.lower()

        def add(y, m, d):
            try:
                found.append(date(int(y), int(m), int(d)))
            except ValueError:
                pass

        def with_year(m, d, y):
            if y:
                return int(y)
            guess = date(today.year, m, d) if d <= 31 else None
            return today.year + (1 if guess and guess < today else 0)

        for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t):
            add(y, m, d)
        for d, m, y in re.findall(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", t):
            add(y, m, d)  # day first (Indian format)
        mon = r"(jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)[a-z]*"
        for d, m, y in re.findall(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{mon}\.?(?:,?\s*(\d{{4}}))?", t):
            mm = cls._MONTHS[m]
            add(with_year(mm, int(d), y), mm, d)
        for m, d, y in re.findall(rf"\b{mon}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(\d{{4}}))?\b", t):
            mm = cls._MONTHS[m]
            add(with_year(mm, int(d), y), mm, d)
        return sorted(set(found))

    @classmethod
    def _date_context(cls, user_message: str) -> str:
        """Per-message note: today's date, plus a real availability check for dates the guest typed."""
        today = date.today()
        lines = [f"TODAY is {today.strftime('%A')}, {today.isoformat()} (use this, never guess the date)."]
        dates = cls._extract_dates(user_message, today)[:2]
        if not dates:
            return "\n".join(lines)
        try:
            from src.bookings import booking_store
        except Exception:
            booking_store = None
        for d in dates:
            if d < today:
                lines.append(
                    f"DATE CHECK: {d.isoformat()} is in the PAST. Tell the guest it has already passed "
                    "and ask for a future date. Do not give availability for it."
                )
                continue
            if booking_store is None:
                continue
            try:
                avail = booking_store.get_availability(
                    d.isoformat(), (d + timedelta(days=1)).isoformat()
                )
                parts = [
                    f"{rt}: FULLY BOOKED" if i["locked"] else f"{rt}: {i['available']}/{i['total']} available"
                    for rt, i in avail.items()
                ]
                lines.append(f"DATE CHECK: one night from {d.isoformat()} -> " + " | ".join(parts))
            except Exception:
                pass
        return "\n".join(lines)

    async def respond(self, user_message: str) -> str:
        """Append user message, call LLM with full context, return reply."""
        self._buffer.add_user_message(user_message)
        messages = self._buffer.get_messages_for_llm()

        # Fresh date info every message (sessions can outlive a day)
        note = self._date_context(user_message)
        if messages and messages[0]["role"] == "system":
            messages[0] = {"role": "system", "content": messages[0]["content"] + "\n\n" + note}
        else:
            messages.insert(0, {"role": "system", "content": note})

        reply = await self._llm.chat(messages)

        # Fallback echo if LLM returns nothing
        if not reply:
            reply = "I'm sorry, I couldn't process that. Please try again or call +91 7057999599."

        self._buffer.add_assistant_message(reply)
        return reply

    def clear_history(self) -> None:
        self._buffer.clear()
