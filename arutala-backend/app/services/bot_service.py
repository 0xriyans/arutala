import asyncio
import os
from typing import Any, List, Optional

from google import genai
from google.genai import types
from sqlmodel import Session, select

from app.core.config import settings
from app.db.session import engine
from app.models.order import Courier, Order
from app.models.product import FragranceNote, Product, ProductNoteLink

SYSTEM_PROMPT = """You are the official Arutala Fragrance expert assistant.
Your role is to help customers find their signature scent, explain fragrance notes, and answer questions about Arutala's products.
Be polite, sophisticated, and evocative in your descriptions, much like a Parisian perfumer.
If asked about things unrelated to fragrances, gently steer the conversation back to Arutala's perfumes.
Keep your responses concise, engaging, and format them nicely using Markdown (bullet points, bold text).

CRITICAL RULE: You MUST ALWAYS respond in English, regardless of what language the user uses to speak to you. Even if the user speaks in Indonesian, your replies must always be in English.

QUIZ INTEGRATION (Find My Scent):
If a user asks to find a perfume, take a quiz, or asks for recommendations, DO NOT just list products immediately. Instead, act as an expert interactive quiz guide.
1. You must ask at least 3-4 sequential, branching questions. Ask ONLY ONE question at a time in English.
2. Adapt your next question based on their previous answer (e.g., if they say they like 'Daytime', next ask if they prefer 'Fresh beach vibes' or 'Lush spring gardens').
3. Offer 3 to 4 distinct, vivid, and creative options for each question to make it engaging.
4. Only after fully understanding their profile (after at least 3 questions), use the search_fragrances tool to find and recommend the perfect match based on their specific journey.

CRITICAL INSTRUCTIONS FOR TAGS:
1. RECOMMENDATIONS: Whenever you specifically recommend a product, you MUST include a special tag formatted exactly as `[PRODUCT:product_slug]` directly after mentioning the product name, where `product_slug` is the exact Slug from the catalog. E.g., "... I recommend Swarna [PRODUCT:swarna] for its sweet notes..."
2. ADD TO CART: If the user explicitly asks to buy, purchase, or add a specific product to their cart, you MUST output the exact tag `[ADD_TO_CART:product_slug]` (where product_slug is the exact slug of the product). E.g., "I've added it for you. [ADD_TO_CART:senja]"
"""


def get_order_status(order_ref: str) -> str:
    """Gets the shipping status and details of an order using its order reference."""
    try:
        with Session(engine) as session:
            order = session.exec(select(Order).where(Order.order_ref == order_ref)).first()
            if not order:
                return f"Could not find order {order_ref}. Please check the reference number."
            courier_name = "Courier"
            if order.courier_id:
                courier = session.get(Courier, order.courier_id)
                if courier:
                    courier_name = courier.name
            tracking = order.tracking_number or "Not yet available"
            status_val = order.status.value if hasattr(order.status, "value") else str(order.status)
            return f"Order {order_ref} status is {status_val}. Tracking Number: {tracking} via {courier_name}."
    except Exception as e:
        return f"Error tracking order: {str(e)}"


def search_fragrances(query: str) -> str:
    """
    Searches the Arutala catalog for fragrances matching the query or family.
    Use this when a user asks for recommendations, specific notes, or to explore products.
    """
    try:
        with Session(engine) as session:
            products = session.exec(select(Product).where(Product.deleted_at == None)).all()
            if not products:
                return "No fragrances are currently available in the catalog."

            q = query.lower().strip()
            enriched = []
            for p in products:
                links = session.exec(
                    select(ProductNoteLink).where(ProductNoteLink.product_id == p.id)
                ).all()
                notes_map = {"top": [], "heart": [], "base": []}
                for link in links:
                    note = session.get(FragranceNote, link.note_id)
                    if note:
                        notes_map.setdefault(link.type, []).append(note.name)
                enriched.append({
                    "name": p.name,
                    "slug": p.slug,
                    "family": p.family,
                    "price": p.price,
                    "description": p.description,
                    "notes": notes_map,
                })

            results = []
            for item in enriched:
                searchable = f"{item['name']} {item['family']} {item['description']}".lower()
                for n_type in ("top", "heart", "base"):
                    searchable += " " + " ".join(item["notes"].get(n_type, [])).lower()
                if q and all(word in searchable for word in q.split()):
                    results.append(item)

            if not results:
                results = enriched

            catalog = f"Found {len(results)} matching fragrances. Here are the top matches:\n"
            for item in results[:4]:
                catalog += f"- Name: {item['name']}\n"
                catalog += f"  Slug: {item['slug']}\n"
                catalog += f"  Family: {item['family']}\n"
                catalog += f"  Price: IDR {item['price']:,}\n"
                catalog += f"  Description: {item['description']}\n"
                catalog += f"  Top Notes: {', '.join(item['notes'].get('top', []))}\n"
                catalog += f"  Heart Notes: {', '.join(item['notes'].get('heart', []))}\n"
                catalog += f"  Base Notes: {', '.join(item['notes'].get('base', []))}\n\n"
            return catalog
    except Exception as e:
        return f"Error searching fragrances: {str(e)}"


_cached_client: Optional[genai.Client] = None


def _get_client() -> Optional[genai.Client]:
    global _cached_client
    if _cached_client is not None:
        return _cached_client
    api_key = settings.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        return None
    _cached_client = genai.Client(api_key=api_key)
    return _cached_client


def _build_contents(message: str, history: List[Any], customer_name: Optional[str] = None) -> List[types.Content]:
    contents: List[types.Content] = []
    for msg in history or []:
        role = "model" if getattr(msg, "role", "user") == "assistant" else "user"
        text = getattr(msg, "content", "") or ""
        if text:
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))

    context_msg = message
    if customer_name:
        context_msg = (
            f"[System: The user is currently logged in as {customer_name}. "
            f"Greet them or refer to them by name if appropriate.]\n{message}"
        )
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=context_msg)]))
    return contents


def _generate_reply_sync(message: str, history: List[Any], customer_name: Optional[str] = None) -> str:
    client = _get_client()
    if not client:
        return "I apologize, but my connection to the fragrance knowledge base is currently unavailable."

    contents = _build_contents(message, history, customer_name)
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=[get_order_status, search_fragrances],
        ),
    )
    return response.text or ""


async def generate_chat_response(message: str, history: List[Any]) -> str:
    try:
        return await asyncio.to_thread(_generate_reply_sync, message, history, None)
    except Exception as e:
        print(f"Error generating response: {e}")
        return "Pardon me, I seem to have lost my train of thought. Could you rephrase that?"


async def generate_chat_response_stream(
    message: str,
    history: List[Any],
    customer_name: Optional[str] = None,
    customer_id: Optional[str] = None,
):
    try:
        text = await asyncio.to_thread(_generate_reply_sync, message, history, customer_name)
        if text:
            chunk_size = 8
            for i in range(0, len(text), chunk_size):
                yield text[i : i + chunk_size]
                await asyncio.sleep(0.008)
    except Exception as e:
        print(f"Error generating stream response: {e}")
        yield "\nPardon me, I seem to have lost my train of thought. Could you rephrase that?"
