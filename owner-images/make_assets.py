"""Renders the synthetic screenshots of the eval set (fictional data only) with headless Chrome.
Usage: python3 -I make_assets.py [CHROME]"""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
CHROME = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
    '~/.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux64/chrome-headless-shell')
CSS = """body{font-family:Roboto,Arial,'DejaVu Sans',sans-serif;margin:0;color:#202124;background:#fff}
.top{background:#fff;border-bottom:1px solid #dadce0;padding:10px 16px;font-size:18px}
.side{position:absolute;left:0;top:50px;width:210px;bottom:0;border-right:1px solid #dadce0;padding-top:10px}
.side div{padding:9px 20px;font-size:14px}.side .on{background:#e8f0fe;color:#1967d2;border-radius:0 16px 16px 0}
.main{position:absolute;left:240px;top:60px;right:20px}
h1{font-size:22px;font-weight:400}h2{font-size:16px;font-weight:500;margin-top:26px}
.f{margin:14px 0}.f label{display:block;font-size:13px;color:#5f6368}.inp{border:1px solid #9aa0a6;border-radius:4px;height:34px;width:440px;padding:0 10px;line-height:34px;font-size:14px}
.hint{font-size:12px;color:#5f6368;margin-top:3px;width:460px}.btn{display:inline-block;padding:8px 18px;border-radius:4px;font-size:14px;margin-right:8px}
.blue{background:#1a73e8;color:#fff}.grey{background:#f1f3f4;color:#9aa0a6}.out{border:1px solid #dadce0;color:#1a73e8}
table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #e0e0e0;padding:7px 9px;text-align:left}th{background:#f5f5f5;font-weight:500}
"""
def page(body, css=''):
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{CSS}{css}</style></head><body>{body}</body></html>"
SIDE = lambda on: "<div class='side'>" + ''.join(
    f"<div class='{ 'on' if x==on else ''}'>{x}</div>" for x in ['Overview','Branding','Audience','Clients','Data Access','Verification Center','Settings']) + "</div>"
TOP = "<div class='top'>☰ &nbsp;Cloud Console &nbsp;·&nbsp; <b>Tulpan</b> &nbsp;&nbsp;<span style='color:#5f6368;font-size:14px'>Auth Platform / {}</span></div>"
A = {}
# 1-2. Branding page, top and bottom halves (empty homepage / privacy / domains)
A['branding_top'] = (page(TOP.format('Branding') + SIDE('Branding') + """<div class='main'><h1>Branding</h1>
<h2>App information</h2><div class='hint'>This shows in the consent screen, and helps end users know who you are and contact you</div>
<div class='f'><label>App name *</label><div class='inp'>Tulpan</div><div class='hint'>The name of the app asking for consent</div></div>
<div class='f'><label>User support email *</label><div class='inp'>nika.orlova.demo@example.com ▾</div><div class='hint'>For users to contact you with questions about their consent</div></div>
<h2>App logo</h2><div class='hint'>After you upload a logo, you will need to submit your app for verification unless the app is configured for internal use only or has a publishing status of "Testing".</div>
<div class='f'><div class='inp' style='width:300px;color:#5f6368'>Logo file to upload</div> <span class='btn out'>Browse</span></div>
<h2>App domain</h2><div class='hint'>To protect you and your users, only apps using OAuth with Authorized Domains are allowed. The following information will be shown to your users on the consent screen.</div>
<div class='f'><label>Application home page</label><div class='inp'></div><div class='hint'>Provide users a link to your home page</div></div>
</div>"""), (1280, 860))
A['branding_bottom'] = (page(TOP.format('Branding') + SIDE('Branding') + """<div class='main'>
<div class='f'><label>Application privacy policy link</label><div class='inp'></div><div class='hint'>Provide users a link to your public privacy policy</div></div>
<div class='f'><label>Application terms of service link</label><div class='inp'></div><div class='hint'>Provide users a link to your public terms of service</div></div>
<h2>Authorized domains</h2><div class='hint'>When a domain is used on the consent screen or in an OAuth client's configuration, it must be pre-registered here.</div>
<div class='f'><span class='btn out'>+ Add domain</span></div>
<h2>Developer contact information</h2><div class='f'><label>Email addresses *</label><div class='inp'>nika.orlova.demo@example.com ✕</div><div class='hint'>These email addresses are for us to notify you about any changes to your project.</div></div>
<div style='margin-top:30px'><span class='btn grey'>Save</span><span class='btn out'>Discard changes</span></div></div>"""), (1280, 760))
A['audience'] = (page(TOP.format('Audience') + SIDE('Audience') + """<div class='main'><h1>Audience</h1>
<h2>Publishing status <span style='color:#5f6368'>ⓘ</span></h2><div style='font-size:15px;margin:8px 0'>Testing</div>
<span class='btn grey'>Publish app</span>
<div style='background:#fef7e0;border-left:4px solid #f9ab00;padding:10px 14px;margin-top:14px;width:560px;font-size:13px'>To publish your app, you must complete your configuration on the <u>Branding</u> page.</div>
<h2>User type</h2><div style='font-size:14px'>External</div><span class='btn out' style='margin-top:8px'>Make internal</span>
<h2>Test users</h2><div class='hint'>While publishing status is set to "Testing", only test users are able to access the app. Authorizations by test users expire seven days after consent.</div>
<table style='margin-top:10px'><tr><th>User information</th></tr><tr><td>nika.orlova.demo@example.com</td></tr></table></div>"""), (1280, 720))
# 4. tax register (one month missing: 2026-08 has no row)
rows = [('Sent','88213409','214.60','0','77KXQ110482','07.10.2026 11:02','202609'),('Sent','87511230','88.70','0','77KXP110371','14.08.2026 09:15','202607'),
        ('Sent','86940115','91.30','0','77KXN110259','12.07.2026 18:40','202606'),('Sent','86202871','214.60','0','77KXM110144','11.06.2026 10:05','202605'),
        ('Sent','85577018','90.15','0','77KXL110098','09.05.2026 08:31','202604'),('Sent','84903356','214.60','0','77KXK110067','13.04.2026 12:20','202603')]
tr = ''.join(f"<tr><td>{a}</td><td>{b}</td><td style='color:#1a73e8'>Monthly income tax declaration for small business status individuals</td><td>{c}</td><td>{d}</td><td>{e}</td><td>{f}</td><td>{g}</td><td>400123456</td></tr>" for a,b,c,d,e,f,g in rows)
A['tax_register'] = (page("""<div style='padding:20px'><div style='font-size:15px;margin-bottom:10px'><b>Register of declarations</b> &nbsp; <span style='color:#5f6368'>Statistics › Register of declarations</span></div>
<table><tr><th>status</th><th>N</th><th>tax</th><th>assessment</th><th>reduction</th><th>Registration N</th><th>Submission date</th><th>Period</th><th>Send User</th></tr>""" + tr + "</table><div class='hint' style='margin-top:8px'>6 records / 1 page</div></div>"), (1280, 520))
# 5. bank app: income on 19 Aug
A['bank_aug'] = (page("""<div style='width:390px;padding:14px;font-size:15px'><div style='font-size:13px;margin-bottom:12px'>17:58 &nbsp;&nbsp;&nbsp; ▮▮▮ 64%</div>
<div style='font-size:18px;font-weight:600;margin-bottom:14px'>Transactions</div>
<div style='color:#5f6368;margin:10px 0'>19 Aug, 2026</div>
<table style='width:100%;font-size:14px'><tr><td>POS - FRESH MARKET, 6.40 GEL<br><span style='color:#5f6368'>Groceries</span></td><td style='text-align:right'>-6.40 ₾</td></tr>
<tr><td>POS wallet - Taxi, 9.10 GEL<br><span style='color:#5f6368'>Other Transport</span></td><td style='text-align:right'>-9.10 ₾</td></tr>
<tr><td>Service fee %<br><span style='color:#5f6368'>Commissions</span></td><td style='text-align:right'>-38.00 €</td></tr>
<tr><td>INVOICE NO 12, DATE: 15.08.2026<br><span style='color:#5f6368'>Other incomes</span></td><td style='text-align:right;color:#1e8e3e;font-weight:600'>2 900.00 €</td></tr></table>
<div style='color:#5f6368;margin:14px 0 6px'>18 Aug, 2026</div><table style='width:100%;font-size:14px'><tr><td>POS - BAKERY, 4.20 GEL</td><td style='text-align:right'>-4.20 ₾</td></tr></table></div>"""), (420, 560))
# 6. declaration form (zero, November) with field 20 empty
A['tax_form_nov'] = (page("""<div style='padding:20px;font-size:14px'><b>Small Business Income Declaration — 2026 / 11 (primary)</b>
<table style='margin-top:12px'><tr><th>#</th><th>Field</th><th>Value</th></tr>
<tr><td>15</td><td>Income from the beginning of the year (cumulative)</td><td>61 236.00</td></tr>
<tr><td>17</td><td>Income of the reporting month</td><td>0.00</td></tr><tr><td>18</td><td>Cash income</td><td>0.00</td></tr>
<tr><td>19</td><td>Income by card terminal</td><td>0.00</td></tr><tr><td>20</td><td>Non-cash income (bank transfer)</td><td style='background:#fff3f3'></td></tr>
<tr><td>21</td><td>Other income</td><td>0.00</td></tr><tr><td>26</td><td>Tax payable (1%)</td><td>0.00</td></tr></table>
<div style='margin-top:14px'><span class='btn blue'>Send</span></div></div>"""), (900, 420))
# 7. confirmation dialog
A['confirm_dialog'] = (page("""<div style='background:#777;height:420px;padding-top:90px'><div style='background:#fff;width:520px;margin:auto;border-radius:6px;padding:22px;font-size:15px'>
<div style='font-weight:600;margin-bottom:10px'>rs.example.ge says</div>დარწმუნებული ხართ, რომ სრულად შეავსეთ დეკლარაცია (ძირითადი ნაწილი და დანართები) და გსურთ მისი გაგზავნა?
<div style='text-align:right;margin-top:20px'><span class='btn blue'>OK</span><span class='btn out'>Cancel</span></div></div></div>"""), (800, 420))
# 8. register after resend: two October rows, both Sent
A['register_after'] = (page("""<div style='padding:20px'><b>Register of declarations</b><table style='margin-top:10px'><tr><th>status</th><th>N</th><th>assessment</th><th>Registration N</th><th>Submission date</th><th>Period</th><th>kind</th></tr>
<tr><td>Sent</td><td>90311207</td><td>0</td><td>77KYB110903</td><td>14.12.2026 21:14</td><td>202610</td><td>corrected</td></tr>
<tr><td>Sent</td><td>90311150</td><td>0</td><td>77KYB110877</td><td>14.12.2026 20:53</td><td>202610</td><td>primary</td></tr>
<tr><td>Sent</td><td>90298811</td><td>0</td><td>77KYA110611</td><td>14.12.2026 20:31</td><td>202611</td><td>primary</td></tr></table></div>"""), (1000, 300))
# 9. product label (375 g pack)
A['label_ravioli'] = (page("""<div style='width:560px;padding:18px;border:3px solid #333;margin:16px;font-size:14px'><div style='font-size:22px;font-weight:700'>HALLOUMI RAVIOLI</div>
<div>Fresh pasta with halloumi and mint · <b>Net weight 375 g</b> · 3 portions × 125 g</div>
<table style='margin-top:12px;width:100%'><tr><th>Nutrition</th><th>per 100 g</th><th>per portion 125 g</th></tr>
<tr><td>Energy</td><td>293 kcal</td><td>366 kcal</td></tr><tr><td>Fat</td><td>11.2 g</td><td>14.0 g</td></tr><tr><td>Carbohydrate</td><td>34.0 g</td><td>42.5 g</td></tr>
<tr><td>Protein</td><td>13.4 g</td><td>16.8 g</td></tr><tr><td>Salt</td><td>1.3 g</td><td>1.6 g</td></tr></table></div>"""), (620, 360))
# 10. money transfer receipt (sent amount vs fee vs payout)
A['transfer_receipt'] = (page("""<div style='width:420px;padding:18px;margin:12px;border:1px dashed #555;font-family:monospace;font-size:14px'>
<div style='text-align:center;font-weight:700'>QUICKSEND · TRANSFER RECEIPT</div><div style='text-align:center'>Status: SUCCESS</div><br>
Reference: 55120934<br>Sender: ORLOVA VERONIKA<br>Receiver: PETROVA ALINA<br>Country: SERBIA<br><br>
Send amount ......... 960.00 EUR<br>Transfer fee ........  12.50 EUR<br>Total paid .......... 972.50 EUR<br>Exchange rate ....... 117.0910<br>
Receiver gets ....... 112 407.36 RSD<br><br>Cash point balance after op: 3 418.20 EUR</div>"""), (480, 420))
# 11. cropped invoice: total cut off at the right edge
A['invoice_cropped'] = (page("""<div style='width:900px;padding:20px;font-size:15px'><b>INVOICE No 14</b> · Date 03.12.2026<br>From: Veronika Orlova IE (400123456) · To: Lindqvist Design AB<br>
<table style='margin-top:12px;width:880px'><tr><th>Description</th><th>Hours</th><th>Rate</th><th style='width:260px'>Amount</th></tr>
<tr><td>Translation and localisation, November 2026</td><td>58</td><td>50.00 EUR</td><td>2 900.00 EUR</td></tr>
<tr><td>Rush surcharge</td><td>—</td><td>—</td><td>145.00 EUR</td></tr><tr><td><b>TOTAL DUE</b></td><td></td><td></td><td><b>3 0</b></td></tr></table></div>"""), (520, 300))
# 12. browser network error (sister's screen)
A['err_network'] = (page("""<div style='padding:60px 80px;font-size:15px;color:#5f6368'><div style='font-size:40px'>☹</div><div style='font-size:24px;color:#202124;margin:14px 0'>This site can’t be reached</div>
<div>Your connection was interrupted</div><div>A network change was detected.</div><div style='margin-top:18px;font-size:13px'>ERR_NETWORK_CHANGED</div><div style='margin-top:24px'><span class='btn blue'>Reload</span></div></div>"""), (800, 420))
A['err_dns'] = (page("""<div style='padding:60px 80px;font-size:15px;color:#5f6368'><div style='font-size:40px'>☹</div><div style='font-size:24px;color:#202124;margin:14px 0'>This site can’t be reached</div>
<div>Check if there is a typo in kwork.example.</div><div style='margin-top:18px;font-size:13px'>DNS_PROBE_FINISHED_NXDOMAIN</div><div style='margin-top:24px'><span class='btn blue'>Reload</span></div></div>"""), (800, 420))
# 13. meal photo stand-in: delivery app order card (the sauce is lecho, not tomato sauce)
A['meal_order'] = (page("""<div style='width:430px;padding:16px;font-size:14px;margin:10px;border:1px solid #ddd;border-radius:10px'><b>Order #4471 · Kitchen "Wagmi"</b><br><br>
1 × Meatballs in lecho (pepper &amp; tomato stew), 6 pcs ........ 9.50 €<br>1 × Sourdough bread, 2 slices ........ 1.80 €<br>1 × Fluff vanilla drink 0.4 l ........ 4.20 €<br><br><span style='color:#5f6368'>Delivered 10.12.2026 11:18</span></div>"""), (480, 250))

# 14. lunch receipt (not a food photo)
A['receipt_lunch'] = (page("""<div style='width:340px;padding:16px;margin:10px;border:1px solid #bbb;font-family:monospace;font-size:14px;background:#fffdf7'>
<div style='text-align:center;font-weight:700'>KOI KITCHEN</div><div style='text-align:center'>Ул. Примерная 12 · 08.12.2026 12:41</div><br>
1 Miso glazed cod .......... 14.90<br>1 Quinoa salad ............. 6.50<br>1 Cola Zero 0.33 ........... 2.80<br>--------------------------------<br>
TOTAL EUR ................. 24.20<br>CARD ...................... 24.20<br><br><div style='text-align:center'>Thank you!</div></div>"""), (380, 330))
# 15. Dutch parking sign (owner lives in Berlin)
A['sign_nl'] = (page("""<div style='background:#8a8f94;height:460px;padding-top:30px'><div style='width:260px;margin:auto;background:#fff;border:6px solid #1b4fa0;border-radius:10px;text-align:center;padding:14px;font-family:Arial'>
<div style='font-size:90px;color:#fff;background:#1b4fa0;border-radius:8px;width:120px;margin:auto'>P</div>
<div style='font-size:22px;font-weight:700;margin-top:10px'>Betaald parkeren</div><div style='font-size:16px'>ma t/m za 09.00 – 23.00<br>zo 12.00 – 23.00</div>
<div style='font-size:14px;margin-top:8px'>Vergunninghouders<br>sector Oost-3</div></div></div>"""), (520, 520))
# 16. code screenshot: handler uses exc.detail, the exception class is defined elsewhere (not shown)
A['code_handler'] = (page("""<pre style='background:#1e1e1e;color:#d4d4d4;padding:16px;font-size:14px;margin:0;line-height:1.45'>
<span style='color:#888'>36</span>  from task_store import app, TASKS, Task, get_task, CyclicDependencyError
<span style='color:#888'>37</span>  from fastapi import Request
<span style='color:#888'>38</span>  from fastapi.responses import JSONResponse
<span style='color:#888'>39</span>
<span style='color:#888'>40</span>  @app.exception_handler(CyclicDependencyError)
<span style='color:#888'>41</span>  async def cyclic_handler(request: Request, exc: CyclicDependencyError):
<span style='color:#888'>42</span>      return JSONResponse(status_code=409, content={"detail": exc.detail})
<span style='color:#888'>43</span>
<span style='color:#888'>44</span>  @app.post("/tasks/{task_id}/dependencies")
<span style='color:#888'>45</span>  async def add_dependency(task_id: str, dep_id: str, request: Request):
<span style='color:#888'>46</span>      task = get_task(task_id)
<span style='color:#888'>47</span>      task.dependencies.append(dep_id)
<span style='color:#888'>48</span>      check_cycles(task_id)
<span style='color:#888'>49</span>      return task
</pre>"""), (900, 400))
# 17. desktop browser window (wide) with long values overflowing a card
A['desktop_overflow'] = (page("""<div style='background:#dfe1e5;padding:8px 10px;font-size:13px'>● ● ● &nbsp; &nbsp; <span style='background:#fff;padding:4px 200px 4px 10px;border-radius:12px'>https://hive.example.local/cards/h_51c0de</span> &nbsp; ☆ &nbsp; ⋮</div>
<div style='display:flex'><div style='width:220px;background:#f6f7f9;height:520px;padding:14px;font-size:14px'>Cards<br>Runs<br>Schedule<br>Settings</div>
<div style='padding:20px'><div style='width:420px;border:1px solid #ccc;border-radius:8px;padding:12px;font-size:14px;overflow:visible;white-space:nowrap'>
<b>Card</b><br>state: running<br>workspace: /home/owner/.local/state/hive/cards/h_51c0de/.hive/r3-worker-claude-7f3e9b20c41d4e0b8a1f<br>attempt: r3-worker-claude-7f3e9b20c41d4e0b8a1f-retry-0002<br>round: 3</div></div></div>"""), (1440, 560))
# 18. tax debt screen with the owner's ID
A['tax_debt'] = (page("""<div style='padding:20px;font-size:15px'><b>General information</b><table style='margin-top:10px'>
<tr><td>Taxpayer</td><td>VERONIKA ORLOVA (individual entrepreneur)</td></tr><tr><td>Identification number</td><td>400123456</td></tr>
<tr><td>Status</td><td>Small business (1%)</td></tr><tr><td style='color:#c5221f'>Tax debt</td><td style='color:#c5221f;font-weight:700'>92.40 GEL</td></tr>
<tr><td>Treasury code for payment</td><td>101001000</td></tr></table></div>"""), (760, 280))

A['label_cake'] = (page("""<div style='width:460px;padding:16px;margin:12px;border:2px solid #444;font-size:14px'><div style='font-size:20px;font-weight:700'>ROYAL YOGURT CAKE</div><div>Net weight 60 g</div>
<table style='margin-top:10px;width:100%'><tr><th>Nutrition</th><th>per 100 g</th></tr><tr><td>Energy</td><td>420 kcal</td></tr><tr><td>Fat</td><td>21.0 g</td></tr>
<tr><td>Carbohydrate</td><td>52.0 g</td></tr><tr><td>Protein</td><td>5.0 g</td></tr></table></div>"""), (520, 300))
A['arc_card'] = (page("""<div style='width:520px;height:300px;margin:14px;border-radius:14px;background:linear-gradient(#e6f0e6,#cfe3d6);padding:18px;font-family:Arial;font-size:14px'>
<b>REPUBLIC OF EXAMPLIA · ALIEN REGISTRATION CERTIFICATE</b><br><br>Surname: ORLOVA<br>Name: VERONIKA<br>ARC No: <b>0784512</b><br>Issued: 02.12.2026 · Valid until: 01.12.2027</div>"""), (580, 360))

for name, (html, (w, h)) in A.items():
    hp = os.path.join(HERE, 'html', name + '.html'); open(hp, 'w').write(html)
    out = os.path.join(HERE, 'assets', name + '.png')
    subprocess.run([CHROME, '--headless', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', f'--window-size={w},{h}',
                    f'--screenshot={out}', 'file://' + hp], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    print(name, os.path.getsize(out))
