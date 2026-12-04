from .model import K, balance


def drive(body, w, T, B):
    traction_cap = 2 if body['Tm'] >= 30 else 4
    brake_cap = 2 if body['Td'] >= 30 else 4
    t = min(T, traction_cap)
    u = w + t
    Wm = K(u) - K(w)
    b = min(B, brake_cap, u)
    v = u - b
    return dict(w=w, T=T, B=B, traction_cap=traction_cap, brake_cap=brake_cap,
                t=t, u=u, Wm=Wm, Gm=Wm / 4, b=b, v=v, Gd=K(u) - K(v))


def energy(body):
    return body['Tm'] + body['Td'] - 40


def settle(body, cool, drive=None):
    page = dict(drive or dict(Wm=0, Gm=0, Gd=0))
    hot_m, hot_d = body['Tm'] + page['Gm'], body['Td'] + page['Gd']
    Cm, Cd = (min(2, hot_m - 20), min(5, hot_d - 20)) if cool else (0, 0)
    new = dict(Tm=hot_m - Cm, Td=hot_d - Cd)
    page.update(cool=cool, Tm=body['Tm'], Td=body['Td'], Cm=Cm, Cd=Cd,
                Tm_end=new['Tm'], Td_end=new['Td'])
    entering = K(page['w']) + page['Wm'] + page['Gm'] if drive is not None else 0
    leaving = K(page['v']) if drive is not None else 0
    page['energy'] = balance(energy(body) + entering, energy(new) + leaving + Cm + Cd)
    reasons = [] if cool else ['COOLING_LOSS']
    if new['Tm'] >= 42:
        reasons.append('MOTOR_HOT')
    if new['Td'] >= 42:
        reasons.append('DISC_HOT')
    return new, page, reasons
