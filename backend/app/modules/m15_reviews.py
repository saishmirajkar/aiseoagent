"""Module 15: Google reviews.

* Standing: rating and number of reviews against the businesses that rank near you on Maps.
* Recency: how long since the newest review, and how many arrived in the last 90 days.
* Replies: how many reviews the owner answered; unanswered low ratings come with AI draft replies (to edit and
  post yourself; nothing is posted automatically).
* Themes: what customers praise and complain about, from the review text.
"""
from __future__ import annotations

from statistics import median

from app.datalayer.keyword_data import DataUnavailable
from app.datalayer.local_data import review_age_days
from app.llm.client import INT, LLMError, STR, arr, enum, obj
from app.modules.base import (
    AuditContext, Category, CheckModule, CheckResult, CheckSpec, FindingItem, Integration, Level, Need, Status,
)
from app.modules.local_common import NOT_LOCAL, is_local, site_nap, snapshot

H, M, L = Level.HIGH, Level.MED, Level.LOW
THEMES_SYSTEM = """You read Google reviews of one business for its owner. List recurring themes customers praise and
complain about, each with how many reviews mention it (count only reviews you were given). Only include a theme
mentioned by at least two reviews, or a single serious complaint (safety, fraud, discrimination). Give overall
sentiment and a two-sentence summary in plain words. Return JSON."""
THEMES_SCHEMA = obj({"sentiment": enum("positive", "mixed", "negative"), "summary": STR,
                     "praise": arr(obj({"theme": STR, "reviews": INT})),
                     "complaints": arr(obj({"theme": STR, "reviews": INT}))})
REPLY_SYSTEM = """Draft short, polite owner replies to Google reviews. For each review: thank the reviewer, address
the specific point without arguing or sharing private details, and invite them to get in touch to put it right.
Under 400 characters each, no discounts or promises you can't know the owner would make. Return JSON with one
reply per review id."""
REPLY_SCHEMA = obj({"replies": arr(obj({"id": INT, "reply": STR}))})


class Reviews(CheckModule):
    key = "reviews"
    number = 15
    name = "Google Reviews"
    category = Category.LOCAL
    needs = frozenset({Need.SITE_FACTS})
    integrations = frozenset({Integration.GBP, Integration.LLM})
    depends_on = ("gbp",)
    checks = (
        CheckSpec("reviews.standing", "Rating and number of reviews vs nearby competitors", H, H,
                  "Reviews are one of Google's main local ranking signals and what customers compare first.",
                  "Ask every happy customer for a review (a short link or QR code after each job works best)."),
        CheckSpec("reviews.recency", "Recent reviews", M, M,
                  "A steady flow of new reviews shows Google and customers the business is active.",
                  "Make asking for a review part of every completed job or order."),
        CheckSpec("reviews.replies", "Replies to reviews", M, L,
                  "Replying shows customers you listen; an unanswered bad review is read as the last word.",
                  "Reply to every review, starting with unanswered low ratings (drafts included)."),
        CheckSpec("reviews.themes", "What customers say", M, M,
                  "Recurring complaints cost customers; recurring praise is what to feature on your site.",
                  "Fix the recurring complaints, and use the praised points in your page copy and listing."),
    )

    async def run(self, ctx: AuditContext) -> list[CheckResult]:
        if not is_local(ctx, site_nap(ctx)):
            return [self.not_applicable(c.id, NOT_LOCAL) for c in self.checks]
        snap = await snapshot(ctx)
        if snap.error:
            return [self.not_checked(c.id, snap.error) for c in self.checks]
        li = snap.listing
        if li is None:
            return [self.not_applicable(c.id, "No Google Maps listing found (see Google Business Profile)")
                    for c in self.checks]
        src = [snap.provider]
        out = [self._standing(li, snap, src)]
        reviews, err = [], None
        if li.reviews_count:
            try:
                reviews = await ctx.local.reviews(li, ctx.inputs.language)
            except DataUnavailable as e:
                err = str(e)
            except Exception as e:
                err = f"Could not fetch reviews: {type(e).__name__}: {e}"[:300]
        if not li.reviews_count:
            return out + [self.not_applicable(c.id, "The listing has no reviews yet") for c in self.checks[1:]]
        if err or not reviews:
            reason = err or "The data source returned no review text"
            return out + [self.not_checked(c.id, reason) for c in self.checks[1:]]
        partial = not snap.has_replies  # Places: up to 5 "most relevant" reviews, no replies
        sample = {"analysed": len(reviews), "eligible": li.reviews_count, "unit": "reviews",
                  "how": "the 5 Google shows first" if partial else "the newest ones"}
        out.append(self._recency(reviews, partial, sample, src))
        out.append(await self._replies(ctx, li, reviews, snap.has_replies, sample, src))
        out.append(await self._themes(ctx, li, reviews, sample, src))
        return out

    def _standing(self, li, snap, src) -> CheckResult:
        rivals = [r for r in snap.competitors(n=5) if r.reviews_count is not None]
        mine = {"business": f"{li.name} (you)", "rating": li.rating, "reviews": li.reviews_count or 0}
        rows = [mine] + [{"business": r.name, "rating": r.rating, "reviews": r.reviews_count, "maps_position": r.rank}
                         for r in rivals]
        if not rivals:
            if not li.reviews_count:
                return self.result("reviews.standing", Status.FAIL, "No Google reviews yet",
                                   items=[FindingItem(li.maps_url, mine)], affected=1, sources=src)
            return self.result("reviews.standing", Status.PASS if (li.rating or 0) >= 4.2 else Status.WARNING,
                               f"{li.rating:.1f}★ from {li.reviews_count} reviews (no nearby competitors to compare)",
                               items=[FindingItem(li.maps_url, mine)], sources=src)
        med_n = median(r.reviews_count for r in rivals)
        med_r = median(r.rating for r in rivals if r.rating is not None) if any(r.rating for r in rivals) else None
        n, rating = li.reviews_count or 0, li.rating or 0
        if n == 0 or n < med_n / 4 or rating < 4.0:
            status = Status.FAIL
        elif n < med_n or (med_r is not None and rating < med_r - 0.2):
            status = Status.WARNING
        else:
            status = Status.PASS
        you = f"{rating:.1f}★ from {n} reviews" if n else "no reviews"
        them = f"{med_r:.1f}★ from {int(med_n)} reviews" if med_r is not None else f"{int(med_n)} reviews"
        gap = max(0, int(med_n) - n)
        summary = f"You: {you}; typical nearby competitor: {them}" + (f" ({gap} reviews behind)" if gap else "")
        return CheckResult(spec=self.spec("reviews.standing"), status=status, summary=summary,
                           items=[FindingItem(li.maps_url if i == 0 else None, r) for i, r in enumerate(rows)],
                           affected=0 if status == Status.PASS else 1, sources=src)

    def _recency(self, reviews, partial, sample, src) -> CheckResult:
        ages = sorted(a for r in reviews if (a := review_age_days(r)) is not None)
        if not ages:
            return self.not_checked("reviews.recency", "The reviews have no dates")
        newest, recent = ages[0], sum(1 for a in ages if a <= 90)
        ev = {"newest_review_days_ago": newest, "reviews_in_last_90_days": recent if not partial else "unknown"}
        if newest <= 90:
            return self.result("reviews.recency", Status.PASS,
                               f"Newest review {newest} days ago" + ("" if partial else f"; {recent} in the last 90 days"),
                               items=[FindingItem(None, ev)], sources=src)
        if partial:
            return self.not_checked("reviews.recency", "Google Places returns only 5 'most relevant' reviews, so the "
                                                       "newest review can't be confirmed (DataForSEO returns the newest)")
        status = Status.FAIL if newest > 365 else Status.WARNING
        return CheckResult(spec=self.spec("reviews.recency"), status=status,
                           summary=f"No new reviews for {newest} days", items=[FindingItem(None, ev)], affected=1,
                           sources=src, sample=sample)

    async def _replies(self, ctx, li, reviews, has_replies, sample, src) -> CheckResult:
        if not has_replies:
            return self.not_checked("reviews.replies", "Google Places doesn't return owner replies (DataForSEO does)")
        answered = [r for r in reviews if r.reply]
        rate = round(100 * len(answered) / len(reviews))
        open_low = [r for r in reviews if not r.reply and r.rating is not None and r.rating <= 3]
        recent_bad = [r for r in open_low if r.rating <= 2 and (review_age_days(r) or 0) <= 365]
        drafts: dict[int, str] = {}
        if open_low and ctx.llm is not None:
            block = "\n".join(f"[{i}] {r.rating:.0f}★ {r.date or ''}: {r.text[:800]}" for i, r in enumerate(open_low[:5]))
            try:
                data = await ctx.llm.json(task="reviews.replies", role="bulk", system=REPLY_SYSTEM,
                                          user=f"Business: {li.name} ({li.category})\n<data>\n{block}\n</data>",
                                          schema=REPLY_SCHEMA, max_tokens=1500)
                drafts = {int(x["id"]): x["reply"] for x in data.get("replies", []) if "id" in x}
            except LLMError:
                drafts = {}
        items = [FindingItem(li.maps_url, {"rating": r.rating, "date": r.date, "review": r.text[:300] or "(no text)",
                                           "author": r.author},
                             generated_fix=({"type": "review_reply", "text": drafts[i]} if i in drafts else None))
                 for i, r in enumerate(open_low[:10])]
        if recent_bad:
            status = Status.FAIL
        elif rate < 50 or open_low:
            status = Status.WARNING
        else:
            status = Status.PASS
        summary = (f"Replied to {len(answered)} of {len(reviews)} recent reviews ({rate}%)"
                   + (f"; {len(open_low)} rating(s) of 3★ or less unanswered" if open_low else ""))
        return CheckResult(spec=self.spec("reviews.replies"), status=status, summary=summary, items=items,
                           affected=len(open_low) if open_low else (0 if status == Status.PASS else 1),
                           sources=src + ([f"AI reply drafts ({ctx.settings.llm.bulk_model})"] if drafts else []),
                           sample=sample)

    async def _themes(self, ctx, li, reviews, sample, src) -> CheckResult:
        texts = [r for r in reviews if r.text]
        if len(texts) < 3:
            return self.not_checked("reviews.themes", f"Only {len(texts)} review(s) with text to read")
        if ctx.llm is None:
            return self.not_checked("reviews.themes", "Anthropic API key not configured (add the ANTHROPIC_API_KEY secret)")
        block = "\n".join(f"- {r.rating:.0f}★: {r.text[:600]}" for r in texts[:40] if r.rating is not None)
        try:
            data = await ctx.llm.json(task="reviews.themes", role="bulk", system=THEMES_SYSTEM,
                                      user=f"Business: {li.name} ({li.category})\n<data>\n{block}\n</data>",
                                      schema=THEMES_SCHEMA, max_tokens=1500)
        except LLMError as e:
            return self.not_checked("reviews.themes", f"LLM analysis failed: {e}")
        complaints = [c for c in data.get("complaints", []) if c.get("theme")]
        praise = [c for c in data.get("praise", []) if c.get("theme")]
        status = {"positive": Status.PASS, "mixed": Status.WARNING, "negative": Status.FAIL}[data["sentiment"]]
        if status == Status.PASS and any((c.get("reviews") or 0) >= 2 for c in complaints):
            status = Status.WARNING
        fmt = lambda xs: [f"{x['theme']} ({x.get('reviews', '?')} reviews)" for x in xs[:5]]
        return CheckResult(spec=self.spec("reviews.themes"), status=status,
                           summary=data.get("summary") or f"Sentiment: {data['sentiment']}",
                           items=[FindingItem(None, {"praised": fmt(praise), "complaints": fmt(complaints),
                                                     "reviews_read": len(texts[:40])})],
                           affected=0 if status == Status.PASS else 1,
                           sources=src + [f"AI summary ({ctx.settings.llm.bulk_model})"], sample=sample)
