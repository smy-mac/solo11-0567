from .model import K, balance, require


def admit(source):
    require(source == 'rig', 'FORBIDDEN_LOAD_SOURCE')


def energy(body):
    return K(body['w']) + K(body['r'])


def couple(body, v, z, N, *, external=False):
    d = v - z
    j = max(-N / 2, min(d / 2, N / 2))
    w, r = v - j, z + j
    delta = w - r
    L = K(v) + K(z) - K(w) - K(r)
    require(min(w, r, L) >= 0, 'CONSERVATION_ERROR')
    mode = 'DETACHED' if N == 0 else 'SLIP' if delta else 'STICK'
    reasons = ['DETACHED'] if N == 0 else ['SLIP_LIMIT'] if abs(delta) >= 4 else []
    page = dict(N=N, load_source='rig', v=v, z=z, d=d, j=j, w=w, r=r, delta=delta,
                L=L, mode=mode, isolation=0, momentum=balance(v + z, w + r),
                energy=balance(K(v) + K(z), K(w) + K(r) + L))
    if external:
        page['boundary_energy'] = K(v) + K(z) - energy(body)
        page['energy'] = balance(energy(body) + page['boundary_energy'], K(w) + K(r) + L)
    return dict(w=w, r=r, mode=mode), page, reasons


def hold(body):
    isolation = energy(body)
    return dict(w=0, r=0, mode='IDLE'), dict(isolation=isolation, L=0, mode='IDLE',
                                            energy=balance(energy(body), isolation))
