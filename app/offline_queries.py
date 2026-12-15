"""Small, explicit recovery catalog. Unknown requests are never guessed."""

import re


def offline_plan(question: str, context: dict) -> dict | None:
    text = re.sub(r"\s+", " ", question.strip().lower().rstrip("?.!"))
    now = context["reference_time"]
    start = context["month_start"]
    sql = None
    if re.fullmatch(r"how many tickets are (?:currently )?open", text):
        sql = "SELECT COUNT(*) AS open_tickets FROM tickets_tbl WHERE status='Open'"
    elif match := re.fullmatch(r"how many (critical|high(?:[ -]priority)?) tickets are (?:currently )?unresolved", text):
        priority = "Critical" if match[1] == "critical" else "High"
        sql = f"SELECT COUNT(*) AS unresolved_tickets FROM tickets_tbl WHERE priority='{priority}' AND is_unresolved=1"
    elif match := re.fullmatch(r"which agent resolved the most tickets( this month)?", text):
        window = f" AND created_at >= '{start}' AND created_at <= '{now}'" if match[1] else ""
        sql = ("SELECT agent_id, COUNT(*) AS resolved FROM tickets_tbl WHERE status='Resolved'"
               + window + " GROUP BY agent_id ORDER BY resolved DESC, agent_id LIMIT 1")
    elif re.fullmatch(r"which agent has the lowest average customer rating", text):
        sql = ("SELECT agent_id, ROUND(AVG(customer_rating),2) AS avg_rating FROM tickets_tbl "
               "WHERE customer_rating IS NOT NULL GROUP BY agent_id ORDER BY avg_rating, agent_id LIMIT 1")
    elif match := re.fullmatch(r"what is the average customer rating for (billing|technical|general)(?: category)? tickets", text):
        sql = ("SELECT ROUND(AVG(customer_rating),2) AS avg_customer_rating FROM tickets_tbl "
               f"WHERE category='{match[1].title()}'")
    elif match := re.fullmatch(r"show me all critical tickets not resolved within (\d+(?:\.\d+)?) hours", text):
        hours = float(match[1])
        if not 0 < hours <= 87600:
            return None
        sql = (
            "SELECT ticket_id, created_at, status, agent_id, resolution_time_hrs FROM tickets_tbl "
            f"WHERE priority='Critical' AND ((status='Resolved' AND resolution_time_hrs > {hours}) "
            f"OR (is_unresolved=1 AND (julianday('{now}')-julianday(created_at))*24 > {hours})) "
            "ORDER BY created_at, ticket_id"
        )
    elif match := re.fullmatch(r"are there any anomalies in resolution times(?: (this week|this month))?", text):
        return {"kind": "anomalies", "anomaly_type": "slow_resolution",
                "period": {"this week": "week", "this month": "month"}.get(match[1], "all"),
                "explanation": "IQR resolution outliers, using the full dataset as the baseline and filtering by ticket creation date."}
    if sql:
        return {"kind": "sql", "sql": sql,
                "explanation": "Matched a documented offline question and calculated the answer from the loaded tickets."}
    return None
