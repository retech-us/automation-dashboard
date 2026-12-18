"""Category icons, descriptions and the fallback impact text for the Constance guide.

These are the same values the scratch build used (build_page_v2.py). Keep the keys in
step with the category ids that the settings export uses.
"""

ICONS = {
    "match": "\U0001f3af",  # target
    "capture": "\U0001f4f7",  # camera
    "layout": "\U0001f5fa",  # map
    "oos": "\U0001f4e6",  # package
    "tasks": "\u2705",  # check
    "price": "\U0001f3f7",  # label
    "reports": "\U0001f4ca",  # bar chart
    "viewer": "\U0001f50d",  # magnifier
    "mobile": "\U0001f4f1",  # phone
    "data": "\U0001f5c2",  # index cards
    "ai": "\U0001f9e0",  # brain
    "integ": "\U0001f517",  # link
    "platform": "\u2699",  # gear
    "hawkeye": "\U0001f4e1",  # satellite antenna
}

CATEGORY_DESC = {
    "match": "How the system decides which product a photo shows, and matches products to planogram slots and price tags. Thresholds here decide how sure the system must be before it accepts a match.",
    "capture": "Settings for the photos staff take: image quality checks, blur, how scans are sent, and when a photo is retried.",
    "layout": "The planogram (the planned shelf layout), the checks that compare the shelf with it, and how each shelf is split into sections.",
    "oos": "Out-of-stock (OOS) and on-shelf availability (OSA) lists: what is shown, how it is filtered and how items are sorted.",
    "tasks": "The work a store visit creates: tasks, the action list (what must be fixed), corrections, visit history, shifts and surveys.",
    "price": "Price tag checks: matching tags to products, how much mistake is tolerated, and how price tag problems are counted.",
    "reports": "Reports sent by SFTP or email, dashboard links, and the columns and filters inside them.",
    "viewer": "What the store planogram viewer (realogram) shows: column names, filters and the labels for each metric.",
    "mobile": "What staff see and can do on the mobile app.",
    "data": "Importing files and data, and clearing old data on a schedule.",
    "ai": "How the system learns what products look like (feature vectors), and the AI tools shown to users.",
    "integ": "Connections to other systems: webhooks, external APIs, SharePoint, shipments and partner feeds.",
    "platform": "Business hours, instance type, login and security, and general switches for the whole platform.",
    "hawkeye": "Settings for the Hawkeye shelf-camera system: camera health, uploads and captures.",
}

FALLBACK_IMPACT = "Not confirmed from the code. Ask a developer before changing it."
