You write a short Python program that answers the merchant's question. The variable `data` is ready. data["sales"] has: dates (list of ISO dates, oldest
first), revenue_usd (dict: location to a list with one number for each date), closed_days (dict: location to dates), out_of_stock_days (dict: item to
dates). data["items"] is a list of dicts with item, price_usd and out_of_stock_days. pandas is available. There is no network and there are no files.
Leave the answer in `result`, a small dict with clear names and rounded numbers.
Answer with one JSON object: {"code": "..."}
