from .model import K, balance


def load_roller(r, A):
    a = min(A, 2, r)
    z = r - a
    return dict(r=r, A=A, a=a, z=z, Wa=K(r) - K(z))


def settle(device, S, load=None):
    E = device['E']
    Wa = load['Wa'] if load is not None else 0
    q = min(S, E + Wa)
    remaining = E + Wa - q
    page = dict(load or {}, S=S, Wa=Wa, E=E, q=q, E_end=remaining, V2=2 * remaining)
    page['energy'] = (balance(K(load['r']) + E, K(load['z']) + remaining + q)
                      if load is not None else balance(E, remaining + q))
    state = dict(E=remaining, work_ticks=device['work_ticks'] + (load is not None),
                 absorbed=device['absorbed'] + Wa, exported=device['exported'] + q)
    return state, page, ['BUS_OVERVOLTAGE'] if remaining >= 4 else []
