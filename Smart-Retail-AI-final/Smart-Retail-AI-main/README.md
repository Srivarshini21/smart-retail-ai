# StyleHub AI Store

Updated project with these requested features:
- cancel order from customer order details page
- online payment option in checkout (demo success flow)
- vibrant responsive frontend closer to a real fashion store style
- chatbot ticket raising
- streamlined admin panel with unified users and customers management
- product recommendations
- visual search using image URL/style keywords
- sentiment analysis visible in chatbot/admin analytics

## Admin login
- Email: `admin@shopnova.com`
- Password: `Admin@123`

## Run steps
```bash
python -m venv venv
```
#source venv/Scripts/activate
#python -m uvicorn main:app --reload

<!-- cd Smart-Retail-AI-main
python -m uvicorn main:app --reload -->

### Windows PowerShell
```powershell
venv\Scriptsctivate
pip install -r requirements.txt
copy .env.example .env
uvicorn main:app --reload
```

Open:
- Store: `http://127.0.0.1:8000`
- Admin: `http://127.0.0.1:8000/admin`

## Important for old local databases
If you already ran an older version of the project, delete the existing SQLite file once before starting the updated project:

### Windows PowerShell
```powershell
Remove-Item .\data\store.db
```

Then run:
```powershell
uvicorn main:app --reload
```

This is needed because the updated project adds new fields and a support ticket table.

## Payment
This project enables a demo online payment flow:
- choose `Online Payment` on checkout
- order is created with `Paid` status and a payment reference
- choose `Cash on Delivery` for pending payment

## Customer features
- register/login
- view products
- visual search from image URL or style keywords
- receive product recommendations
- place order with address and phone number
- track order using order ID and tracking ID
- cancel non-delivered orders
- chat with AI support bot
- raise support tickets through chatbot

## Admin features
- add products
- edit product prices and stock
- upload RAG knowledge base text files
- update order status
- manage users and customer activity from one admin module
- review commerce analytics, recommendations, forecasting, and anomaly detection

## Notes
- MongoDB is optional. If MongoDB is running, chat logs and mirrored ticket analytics are stored there too.
- Core store and ticket management work with SQLite even without MongoDB.
- RAG uses ChromaDB with text files from `app/knowledge_base`.
