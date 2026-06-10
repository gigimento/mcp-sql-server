import os
import sys
import json
import decimal
import pyodbc
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-sql-server")

DB_SERVER = os.environ.get("DB_SERVER", "localhost")
DB_NAME = os.environ.get("DB_NAME", "YourDatabase")
DB_DRIVER = os.environ.get("DB_DRIVER", "ODBC Driver 17 for SQL Server")
DB_TRUSTED = os.environ.get("DB_TRUSTED_CONNECTION", "yes")

CONN_STR = (
    f"DRIVER={{{DB_DRIVER}}};"
    f"SERVER={DB_SERVER};"
    f"DATABASE={DB_NAME};"
    f"Trusted_Connection={DB_TRUSTED};"
)

def log_debug(message: str):
    print(f"DEBUG: {message}", file=sys.stderr)

def custom_serializer(obj):
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    return str(obj)

def run_query(query, params=None):
    conn = pyodbc.connect(CONN_STR, timeout=10)
    cursor = conn.cursor()
    try:
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
        return conn, cursor
    except Exception as e:
        conn.close()
        raise e

# ---------------------------------------------------------------------------
# BASIC SQL TOOLS
# ---------------------------------------------------------------------------

@mcp.tool()
def test_connection() -> str:
    """Test database connection and return status."""
    try:
        conn = pyodbc.connect(CONN_STR, timeout=5)
        conn.close()
        return json.dumps({"status": "ok", "message": "Connection successful."})
    except Exception as e:
        log_debug(f"Connection failed: {str(e)}")
        return json.dumps({"status": "error", "message": str(e)})

@mcp.tool()
def list_tables() -> str:
    """List all tables in the database."""
    conn = None
    try:
        conn, cursor = run_query("""
            SELECT TABLE_SCHEMA, TABLE_NAME
            FROM INFORMATION_SCHEMA.TABLES
            WHERE TABLE_TYPE='BASE TABLE'
        """)
        rows = cursor.fetchall()
        return json.dumps([{"schema": r[0], "table": r[1]} for r in rows])
    except Exception as e:
        return json.dumps({"error": str(e)})
    finally:
        if conn:
            conn.close()

@mcp.tool()
def query_sql(query: str) -> str:
    """
    Execute an arbitrary SQL query.
    Limited to 100 rows to prevent client overload.
    """
    conn = None
    try:
        log_debug(f"Executing query: {query}")
        conn, cursor = run_query(query)

        if cursor.description is None:
            row_count = cursor.rowcount
            conn.commit()
            return json.dumps({"status": "success", "rows_affected": row_count})

        columns = [c[0] for c in cursor.description]
        rows = cursor.fetchall()

        data = [dict(zip(columns, r)) for r in rows[:100]]

        return json.dumps({
            "status": "success",
            "truncated": len(rows) > 100,
            "total_rows_returned": len(rows),
            "data": data
        }, default=custom_serializer)

    except Exception as e:
        log_debug(f"Query SQL Error: {str(e)}")
        return json.dumps({"status": "error", "message": str(e)})
    finally:
        if conn:
            conn.close()

# ---------------------------------------------------------------------------
# OEE / PRODUCTION METRICS LAYER
# ---------------------------------------------------------------------------

@mcp.tool()
def get_oee_by_line(line: str, start_date: str, end_date: str) -> str:
    """Calculate OEE (Availability, Performance, Quality) for a given line and period."""
    conn = None
    try:
        conn, cursor = run_query("""
            SELECT
                SUM(Runtime),
                SUM(PlannedTime),
                SUM(GoodQty),
                SUM(TotalQty)
            FROM ProductionData WITH (NOLOCK)
            WHERE Line = ?
            AND Date BETWEEN ? AND ?
        """, (line, start_date, end_date))

        row = cursor.fetchone()

        if not row or row[0] is None:
            return json.dumps({"status": "no_data", "message": "No data for the given period."})

        runtime = float(row[0] or 0)
        planned = float(row[1] or 0)
        good = float(row[2] or 0)
        total = float(row[3] or 0)

        availability = (runtime / planned) if planned > 0 else 0
        performance = (total / runtime) if runtime > 0 else 0
        quality = (good / total) if total > 0 else 0

        oee = availability * performance * quality

        return json.dumps({
            "line": line,
            "period": f"{start_date} to {end_date}",
            "metrics": {
                "availability": round(availability, 4),
                "performance": round(performance, 4),
                "quality": round(quality, 4),
                "oee_total": round(oee, 4)
            }
        }, default=custom_serializer)

    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})
    finally:
        if conn:
            conn.close()

@mcp.tool()
def get_downtime_analysis(line: str, start_date: str, end_date: str) -> str:
    """Return aggregated downtime reasons sorted by duration (Top downtime)."""
    conn = None
    try:
        conn, cursor = run_query("""
            SELECT DowntimeReason, SUM(Duration) as TotalMinutes
            FROM Downtime WITH (NOLOCK)
            WHERE Line = ?
            AND Date BETWEEN ? AND ?
            GROUP BY DowntimeReason
            ORDER BY TotalMinutes DESC
        """, (line, start_date, end_date))

        rows = cursor.fetchall()
        return json.dumps([{"reason": str(r[0]), "minutes": float(r[1] or 0)} for r in rows])

    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})
    finally:
        if conn:
            conn.close()

@mcp.tool()
def get_shift_performance(shift: str, date: str) -> str:
    """KPI analytics for a specific shift and date."""
    conn = None
    try:
        conn, cursor = run_query("""
            SELECT
                SUM(GoodQty),
                SUM(RejectQty),
                SUM(PlannedQty)
            FROM ProductionData WITH (NOLOCK)
            WHERE Shift = ?
            AND Date = ?
        """, (shift, date))

        row = cursor.fetchone()

        if not row or row[0] is None:
            return json.dumps({"status": "no_data", "message": f"No data for shift {shift} on {date}."})

        good = float(row[0] or 0)
        reject = float(row[1] or 0)
        planned = float(row[2] or 0)
        total_produced = good + reject

        quality = (good / total_produced) if total_produced > 0 else 0
        achievement = (good / planned) if planned > 0 else 0

        return json.dumps({
            "date": date,
            "shift": shift,
            "production_data": {
                "good_qty": good,
                "reject_qty": reject,
                "total_produced": total_produced,
                "planned_qty": planned
            },
            "kpi": {
                "quality_rate": round(quality, 4),
                "achievement_rate": round(achievement, 4),
                "scrap_rate": round(1 - quality, 4) if total_produced > 0 else 0
            }
        }, default=custom_serializer)

    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})
    finally:
        if conn:
            conn.close()

@mcp.tool()
def get_live_kpi() -> str:
    """Fetch the latest OEE value from the live table."""
    conn = None
    try:
        conn, cursor = run_query("""
            SELECT TOP 1 Line, OEE, Timestamp
            FROM OEE_Live WITH (NOLOCK)
            ORDER BY Timestamp DESC
        """)

        row = cursor.fetchone()

        if not row:
            return json.dumps({"status": "no_data", "message": "OEE_Live table is empty."})

        return json.dumps({
            "line": str(row[0]),
            "oee_current": float(row[1] or 0),
            "timestamp": row[2]
        }, default=custom_serializer)

    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    log_debug("Starting MCP SQL Server...")
    mcp.run(transport="stdio")
