from flask import Flask, request, jsonify, session, send_file, render_template
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from flask_cors import CORS
from io import StringIO
import csv
import os
from datetime import datetime

app = Flask(__name__, static_folder='static', template_folder='templates')
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'super-secret-dev-key')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///taxapp.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
# Allow CORS for local frontend during development
CORS(app, supports_credentials=True)

db = SQLAlchemy(app)

# --------------------
# Models
# --------------------
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

class TaxRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)  # optional owner
    name = db.Column(db.String(200), nullable=False)
    pan = db.Column(db.String(10), nullable=False)
    gross_income = db.Column(db.Float, nullable=False)
    total_deductions = db.Column(db.Float, nullable=False)
    taxable_income = db.Column(db.Float, nullable=False)
    tax_amount = db.Column(db.Float, nullable=False)
    effective_rate = db.Column(db.Float, nullable=False)
    tax_regime = db.Column(db.String(10), nullable=False)
    date = db.Column(db.String(32), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

# --------------------
# Database helpers
# --------------------
@app.cli.command('init-db')
def init_db():
    """Initialize the SQLite database (flask init-db)."""
    db.create_all()
    # Seed default admin user if not exists
    if not User.query.filter_by(username='admin').first():
        u = User(username='admin')
        u.set_password('admin123')
        db.session.add(u)
        db.session.commit()
        print('Created default admin/admin123')
    print('DB initialized.')

# --------------------
# Auth endpoints
# --------------------
@app.route('/api/signup', methods=['POST'])
def signup():
    data = request.json or {}
    username = data.get('username', '').strip()
    password = data.get('password', '')
    if not username or not password:
        return jsonify({'error': 'username and password required'}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({'error': 'username already exists'}), 409
    u = User(username=username)
    u.set_password(password)
    db.session.add(u)
    db.session.commit()
    session['user_id'] = u.id
    session['username'] = u.username
    return jsonify({'message': 'account created', 'username': u.username})

@app.route('/api/login', methods=['POST'])
def login():
    data = request.json or {}
    username = data.get('username', '')
    password = data.get('password', '')
    if not username or not password:
        return jsonify({'error': 'username and password required'}), 400
    user = User.query.filter_by(username=username).first()
    if not user or not user.check_password(password):
        return jsonify({'error': 'invalid credentials'}), 401
    session['user_id'] = user.id
    session['username'] = user.username
    return jsonify({'message': 'logged in', 'username': user.username})

@app.route('/api/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'message': 'logged out'})

@app.route('/api/session', methods=['GET'])
def session_info():
    if 'username' in session:
        return jsonify({'authenticated': True, 'username': session.get('username')})
    return jsonify({'authenticated': False})

# --------------------
# Tax calculation logic (same as frontend)
# --------------------
def compute_tax(gross_income, tax_regime, deductions=0):
    # gross_income is an annual number
    taxable_income = max(0, gross_income - deductions)
    tax = 0.0

    if tax_regime == 'new':
        # new slabs from your frontend
        if taxable_income > 300000:
            remaining = taxable_income
            # slab 1: 0 - 3,00,000 : 0%
            remaining -= 300000
            # slab 2: 3,00,001 - 6,00,000 : 5%
            if remaining > 0:
                slab = min(300000, remaining); tax += slab * 0.05; remaining -= slab
            # slab 3: 6,00,001 - 9,00,000 : 10%
            if remaining > 0:
                slab = min(300000, remaining); tax += slab * 0.10; remaining -= slab
            # slab 4: 9,00,001 - 12,00,000 : 15%
            if remaining > 0:
                slab = min(300000, remaining); tax += slab * 0.15; remaining -= slab
            # slab 5: 12,00,001 - 15,00,000 : 20%
            if remaining > 0:
                slab = min(300000, remaining); tax += slab * 0.20; remaining -= slab
            # slab 6: above 15,00,000 : 30%
            if remaining > 0:
                tax += remaining * 0.30
    else:
        # old regime (as in frontend)
        if taxable_income > 250000:
            remaining = taxable_income
            remaining -= 250000
            if remaining > 0:
                slab = min(250000, remaining); tax += slab * 0.05; remaining -= slab
            if remaining > 0:
                slab = min(500000, remaining); tax += slab * 0.20; remaining -= slab
            if remaining > 0:
                tax += remaining * 0.30

    cess = tax * 0.04
    total_tax = tax + cess
    effective_rate = (total_tax / gross_income * 100) if gross_income > 0 else 0
    return {
        'tax_before_cess': round(tax, 2),
        'cess': round(cess, 2),
        'total_tax': round(total_tax, 2),
        'taxable_income': round(taxable_income, 2),
        'effective_rate': round(effective_rate, 4)
    }

# --------------------
# API: calculate and optionally save
# --------------------
@app.route('/api/calculate', methods=['POST'])
def api_calculate():
    """
    Body JSON:
    {
      "name": "...",
      "pan": "...",
      "basicSalary": 0,
      "hra": 0,
      "otherAllowances": 0,
      "bonusIncentive": 0,
      "otherIncome": 0,
      "taxRegime": "new" or "old",
      "section80c": 0,
      "section80d": 0,
      "save": true/false
    }
    """
    data = request.json or {}
    name = (data.get('name') or '').strip()
    pan = (data.get('pan') or '').strip().upper()
    try:
        basic = float(data.get('basicSalary') or 0)
        hra = float(data.get('hra') or 0)
        otherAllowances = float(data.get('otherAllowances') or 0)
        bonus = float(data.get('bonusIncentive') or 0)
        otherIncome = float(data.get('otherIncome') or 0)
    except ValueError:
        return jsonify({'error': 'income fields must be numeric'}), 400

    taxRegime = data.get('taxRegime', 'new')
    try:
        section80c = float(data.get('section80c') or 0)
        section80d = float(data.get('section80d') or 0)
    except ValueError:
        section80c = section80d = 0

    if not name or not pan or basic <= 0:
        return jsonify({'error': 'name, pan and basicSalary are required (basicSalary > 0)'}), 400

    gross = basic + hra + otherAllowances + bonus + otherIncome
    total_deductions = 0
    if taxRegime == 'old':
        total_deductions = min(section80c, 150000) + min(section80d, 25000)

    calc = compute_tax(gross, taxRegime, total_deductions)
    record = {
        'name': name,
        'pan': pan,
        'gross_income': gross,
        'total_deductions': total_deductions,
        'taxable_income': calc['taxable_income'],
        'tax_amount': calc['total_tax'],
        'effective_rate': calc['effective_rate'],
        'tax_regime': taxRegime,
        'date': datetime.utcnow().strftime('%d-%m-%Y'),
        'timestamp': datetime.utcnow().isoformat()
    }

    if data.get('save', False):
        user_id = session.get('user_id')
        tr = TaxRecord(
            user_id=user_id,
            name=record['name'],
            pan=record['pan'],
            gross_income=record['gross_income'],
            total_deductions=record['total_deductions'],
            taxable_income=record['taxable_income'],
            tax_amount=record['tax_amount'],
            effective_rate=record['effective_rate'],
            tax_regime=record['tax_regime'],
            date=record['date']
        )
        db.session.add(tr)
        db.session.commit()
        record['id'] = tr.id

    return jsonify({'calculation': record})

# --------------------
# Records endpoints
# --------------------
@app.route('/api/records', methods=['GET'])
def get_records():
    # optional filters: year, search
    year = request.args.get('year')
    search = request.args.get('search', '').lower()
    q = TaxRecord.query.order_by(TaxRecord.timestamp.desc())
    if year:
        q = q.filter(TaxRecord.date.contains(str(year)))
    if search:
        q = q.filter((TaxRecord.name.ilike(f'%{search}%')) | (TaxRecord.pan.ilike(f'%{search}%')))
    rows = q.all()
    out = []
    for r in rows:
        out.append({
            'id': r.id,
            'name': r.name,
            'pan': r.pan,
            'grossIncome': r.gross_income,
            'taxableIncome': r.taxable_income,
            'taxAmount': r.tax_amount,
            'effectiveRate': r.effective_rate,
            'taxRegime': r.tax_regime,
            'date': r.date,
            'timestamp': r.timestamp.isoformat()
        })
    return jsonify({'records': out})

@app.route('/api/records/<int:record_id>', methods=['DELETE'])
def delete_record(record_id):
    rec = TaxRecord.query.get(record_id)
    if not rec:
        return jsonify({'error': 'not found'}), 404
    db.session.delete(rec)
    db.session.commit()
    return jsonify({'message': 'deleted'})

@app.route('/api/records/clear', methods=['POST'])
def clear_records():
    TaxRecord.query.delete()
    db.session.commit()
    return jsonify({'message': 'all records removed'})

# --------------------
# CSV Export
# --------------------
@app.route('/api/export', methods=['GET'])
def export_csv():
    rows = TaxRecord.query.order_by(TaxRecord.timestamp.desc()).all()
    si = StringIO()
    writer = csv.writer(si)
    writer.writerow(['Name','PAN','Gross Income','Taxable Income','Tax Amount','Effective Rate','Tax Regime','Date'])
    for r in rows:
        writer.writerow([r.name, r.pan, r.gross_income, r.taxable_income, r.tax_amount, f'{r.effective_rate}%', r.tax_regime, r.date])
    si.seek(0)
    return send_file(
        StringIO(si.getvalue()),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'tax-records-{datetime.utcnow().date().isoformat()}.csv'
    )

# --------------------
# Serve frontend (optional)
# --------------------
@app.route('/')
def index():
    # If you place your HTML in templates/index.html, this will serve it.
    return render_template('index.html')

# --------------------
# Run
# --------------------
if __name__ == '__main__':
    # ensure DB exists
    if not os.path.exists('taxapp.db'):
        with app.app_context():
            db.create_all()
            if not User.query.filter_by(username='admin').first():
                user = User(username='admin')
                user.set_password('admin123')
                db.session.add(user)
                db.session.commit()
            print('Created database and seeded admin account')
    app.run(debug=True, port=5000)
