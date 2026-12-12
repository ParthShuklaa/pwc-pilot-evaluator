"""Maps today's date (IST) to the pilot day number. Edit START for each batch."""
import datetime as dt
START = dt.date(2026, 12, 15)   # Day 1 (Tue); Sunday is skipped
today = (dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)).date()
days = [START + dt.timedelta(d) for d in range(10)]
days = [d for d in days if d.weekday() != 6]
print(days.index(today) + 1 if today in days else 0)
