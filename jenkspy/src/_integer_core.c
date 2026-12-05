/*
 * Exact integer Fisher-Jenks core for jenkspy.
 *
 * This is an optional accelerator for jenkspy.integer.  It is a faithful port
 * of the divide-and-conquer DP in jenkspy/integer.py:
 *   - input distinct values are strictly increasing Python ints with integer
 *     multiplicities (weights);
 *   - every segment cost is the exact within-group sum of squared deviations
 *     kept as an arbitrary-precision rational pair (numerator/denominator);
 *   - the DP uses the Monge/quadrangle monotonicity with divide-and-conquer
 *     optimization;
 *   - reconstruction greedily picks the smallest feasible cut from low to
 *     high, which yields the lexicographically smallest internal upper bound
 *     tuple among all minimum-cost partitions.
 *
 * All arithmetic goes through the Python C API (PyLong), so values beyond
 * float64 exact integer range are handled exactly.  If this extension cannot
 * be loaded, jenkspy.integer transparently falls back to the pure-Python
 * implementation.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdlib.h>

typedef struct {
    PyObject *pw;          /* prefix weight sums   (list of PyLong) */
    PyObject *ps;          /* prefix weighted sum  (list of PyLong) */
    PyObject *pq;          /* prefix weighted sq   (list of PyLong) */
    PyObject **layers;     /* layers[g]: list of (num, den) tuples */
    PyObject *gcd_func;    /* math.gcd callable */
    Py_ssize_t m;          /* number of distinct values */
    int k;                 /* number of classes */
    int g;                 /* layer currently computed */
    Py_ssize_t max_cut;    /* largest feasible first-cut prefix length */
    int error;
} DpCtx;

/* Exact SSE of distinct half-open segment [i, j) as (numerator, denominator).
 * On success *num_out and *den_out are new references. */
static int
segment_cost(PyObject *pw, PyObject *ps, PyObject *pq,
             Py_ssize_t i, Py_ssize_t j,
             PyObject **num_out, PyObject **den_out)
{
    PyObject *W = PyNumber_Subtract(PyList_GET_ITEM(pw, j), PyList_GET_ITEM(pw, i));
    PyObject *S = PyNumber_Subtract(PyList_GET_ITEM(ps, j), PyList_GET_ITEM(ps, i));
    PyObject *Q = PyNumber_Subtract(PyList_GET_ITEM(pq, j), PyList_GET_ITEM(pq, i));
    if (W == NULL || S == NULL || Q == NULL) {
        Py_XDECREF(W); Py_XDECREF(S); Py_XDECREF(Q);
        return -1;
    }
    PyObject *WQ = PyNumber_Multiply(W, Q);
    PyObject *S2 = PyNumber_Multiply(S, S);
    Py_DECREF(S);
    Py_DECREF(Q);
    if (WQ == NULL || S2 == NULL) {
        Py_XDECREF(WQ); Py_XDECREF(S2);
        Py_DECREF(W);
        return -1;
    }
    PyObject *N = PyNumber_Subtract(WQ, S2);
    Py_DECREF(WQ);
    Py_DECREF(S2);
    if (N == NULL) {
        Py_DECREF(W);
        return -1;
    }
    *num_out = N;
    *den_out = W;  /* ownership of the W reference is transferred */
    return 0;
}

/* Add segment rational (sn/sd) to a stored DP rational given as a tuple.
 * On success the two output values are new references. */
static int
candidate_add(PyObject *prev_tuple, PyObject *sn, PyObject *sd,
              PyObject **cn_out, PyObject **cd_out)
{
    PyObject *pn = PyTuple_GET_ITEM(prev_tuple, 0);  /* borrowed */
    PyObject *pd = PyTuple_GET_ITEM(prev_tuple, 1);  /* borrowed */
    PyObject *t1 = PyNumber_Multiply(pn, sd);
    PyObject *t2 = PyNumber_Multiply(sn, pd);
    PyObject *cn = PyNumber_Add(t1, t2);
    PyObject *cd = PyNumber_Multiply(pd, sd);
    Py_XDECREF(t1);
    Py_XDECREF(t2);
    if (cn == NULL || cd == NULL) {
        Py_XDECREF(cn);
        Py_XDECREF(cd);
        return -1;
    }
    *cn_out = cn;
    *cd_out = cd;
    return 0;
}

/* Exact comparison of rationals an/ad vs bn/bd.
 * Returns 1 if left < right, 0 if not, -1 on error. */
static int
rat_lt(PyObject *an, PyObject *ad, PyObject *bn, PyObject *bd)
{
    PyObject *lhs = PyNumber_Multiply(an, bd);
    PyObject *rhs = PyNumber_Multiply(bn, ad);
    if (lhs == NULL || rhs == NULL) {
        Py_XDECREF(lhs);
        Py_XDECREF(rhs);
        return -1;
    }
    int cmp = PyObject_RichCompareBool(lhs, rhs, Py_LT);
    Py_DECREF(lhs);
    Py_DECREF(rhs);
    return cmp;
}

/* Exact equality of rationals an/ad vs bn/bd. */
static int
rat_eq(PyObject *an, PyObject *ad, PyObject *bn, PyObject *bd)
{
    PyObject *lhs = PyNumber_Multiply(an, bd);
    PyObject *rhs = PyNumber_Multiply(bn, ad);
    if (lhs == NULL || rhs == NULL) {
        Py_XDECREF(lhs);
        Py_XDECREF(rhs);
        return -1;
    }
    int cmp = PyObject_RichCompareBool(lhs, rhs, Py_EQ);
    Py_DECREF(lhs);
    Py_DECREF(rhs);
    return cmp;
}

/* Reduce (n, d) by gcd and return a new tuple (rn, rd). */
static PyObject *
reduce_pair(PyObject *n, PyObject *d, PyObject *gcd_func)
{
    PyObject *g = PyObject_CallFunctionObjArgs(gcd_func, n, d, NULL);
    if (g == NULL) {
        return NULL;
    }
    PyObject *rn = PyNumber_FloorDivide(n, g);
    PyObject *rd = PyNumber_FloorDivide(d, g);
    Py_DECREF(g);
    if (rn == NULL || rd == NULL) {
        Py_XDECREF(rn);
        Py_XDECREF(rd);
        return NULL;
    }
    PyObject *tuple = PyTuple_Pack(2, rn, rd);
    Py_DECREF(rn);
    Py_DECREF(rd);
    return tuple;
}

static void
dc_compute(DpCtx *ctx, Py_ssize_t lo, Py_ssize_t hi,
           Py_ssize_t opt_lo, Py_ssize_t opt_hi)
{
    if (ctx->error || lo > hi) {
        return;
    }
    Py_ssize_t mid = (lo + hi) / 2;
    Py_ssize_t cut_lo = opt_lo > mid + 1 ? opt_lo : mid + 1;
    Py_ssize_t cut_hi = opt_hi < ctx->max_cut ? opt_hi : ctx->max_cut;

    PyObject *cur = ctx->layers[ctx->g];
    PyObject *prev = ctx->layers[ctx->g - 1];

    PyObject *best_n = NULL;
    PyObject *best_d = NULL;
    Py_ssize_t best_cut = cut_lo;

    for (Py_ssize_t cut = cut_lo; cut <= cut_hi; cut++) {
        PyObject *sn = NULL, *sd = NULL;
        if (segment_cost(ctx->pw, ctx->ps, ctx->pq, mid, cut, &sn, &sd) < 0) {
            ctx->error = 1;
            Py_XDECREF(best_n);
            Py_XDECREF(best_d);
            return;
        }
        PyObject *prev_tuple = PyList_GET_ITEM(prev, cut);  /* borrowed */
        PyObject *cn = NULL, *cd = NULL;
        if (candidate_add(prev_tuple, sn, sd, &cn, &cd) < 0) {
            Py_DECREF(sn);
            Py_DECREF(sd);
            ctx->error = 1;
            Py_XDECREF(best_n);
            Py_XDECREF(best_d);
            return;
        }
        Py_DECREF(sn);
        Py_DECREF(sd);

        if (best_n == NULL) {
            best_n = cn;
            best_d = cd;
            best_cut = cut;
        } else {
            int lt = rat_lt(cn, cd, best_n, best_d);
            if (lt < 0) {
                Py_DECREF(cn);
                Py_DECREF(cd);
                Py_DECREF(best_n);
                Py_DECREF(best_d);
                ctx->error = 1;
                return;
            }
            if (lt == 1) {
                Py_DECREF(best_n);
                Py_DECREF(best_d);
                best_n = cn;
                best_d = cd;
                best_cut = cut;
            } else {
                Py_DECREF(cn);
                Py_DECREF(cd);
            }
        }
    }

    PyObject *tuple = reduce_pair(best_n, best_d, ctx->gcd_func);
    Py_DECREF(best_n);
    Py_DECREF(best_d);
    if (tuple == NULL) {
        ctx->error = 1;
        return;
    }
    PyList_SET_ITEM(cur, mid, tuple);  /* steals the tuple reference */

    dc_compute(ctx, lo, mid - 1, opt_lo, best_cut);
    dc_compute(ctx, mid + 1, hi, best_cut, opt_hi);
}

static PyObject *
integer_breaks_impl(PyObject *distinct, PyObject *weights, int k)
{
    if (!PyList_Check(distinct) || !PyList_Check(weights)) {
        PyErr_SetString(PyExc_TypeError, "distinct values and weights must be lists");
        return NULL;
    }
    Py_ssize_t m = PyList_GET_SIZE(distinct);
    if (PyList_GET_SIZE(weights) != m) {
        PyErr_SetString(PyExc_ValueError, "weights length must match distinct values");
        return NULL;
    }
    if (k < 1 || (Py_ssize_t)k > m) {
        PyErr_SetString(PyExc_ValueError,
                        "n_classes must be between 1 and the number of distinct values");
        return NULL;
    }

    PyObject *math_mod = PyImport_ImportModule("math");
    if (math_mod == NULL) {
        return NULL;
    }
    PyObject *gcd_func = PyObject_GetAttrString(math_mod, "gcd");
    Py_DECREF(math_mod);
    if (gcd_func == NULL) {
        return NULL;
    }

    PyObject *pw = PyList_New(m + 1);
    PyObject *ps = PyList_New(m + 1);
    PyObject *pq = PyList_New(m + 1);
    PyObject **layers = (PyObject **)calloc((size_t)(k + 1), sizeof(PyObject *));
    Py_ssize_t *cuts = (Py_ssize_t *)malloc((size_t)(k > 1 ? k - 1 : 1) * sizeof(Py_ssize_t));
    if (pw == NULL || ps == NULL || pq == NULL || layers == NULL || cuts == NULL) {
        Py_XDECREF(pw); Py_XDECREF(ps); Py_XDECREF(pq);
        free(layers); free(cuts);
        Py_DECREF(gcd_func);
        PyErr_NoMemory();
        return NULL;
    }

    PyList_SET_ITEM(pw, 0, PyLong_FromLong(0));
    PyList_SET_ITEM(ps, 0, PyLong_FromLong(0));
    PyList_SET_ITEM(pq, 0, PyLong_FromLong(0));

    for (Py_ssize_t i = 0; i < m; i++) {
        PyObject *v = PyList_GET_ITEM(distinct, i);   /* borrowed */
        PyObject *w = PyList_GET_ITEM(weights, i);   /* borrowed */

        PyObject *wv = PyNumber_Multiply(w, v);
        PyObject *wvv = PyNumber_Multiply(wv, v);
        PyObject *pw_next = PyNumber_Add(PyList_GET_ITEM(pw, i), w);
        PyObject *ps_next = PyNumber_Add(PyList_GET_ITEM(ps, i), wv);
        PyObject *pq_next = PyNumber_Add(PyList_GET_ITEM(pq, i), wvv);
        Py_XDECREF(wv);
        Py_XDECREF(wvv);
        if (pw_next == NULL || ps_next == NULL || pq_next == NULL) {
            Py_XDECREF(pw_next); Py_XDECREF(ps_next); Py_XDECREF(pq_next);
            goto cleanup_tables;
        }
        PyList_SET_ITEM(pw, i + 1, pw_next);
        PyList_SET_ITEM(ps, i + 1, ps_next);
        PyList_SET_ITEM(pq, i + 1, pq_next);
    }

    DpCtx ctx;
    ctx.pw = pw; ctx.ps = ps; ctx.pq = pq;
    ctx.layers = layers; ctx.gcd_func = gcd_func;
    ctx.m = m; ctx.k = k; ctx.error = 0;

    /* Base layer: one group covering the whole suffix [s, m). */
    PyObject *base = PyList_New(m + 1);
    if (base == NULL) {
        goto cleanup_tables;
    }
    layers[1] = base;
    PyList_SET_ITEM(base, m, Py_BuildValue("(ii)", 0, 1));
    for (Py_ssize_t s = 0; s < m; s++) {
        PyObject *sn = NULL, *sd = NULL;
        if (segment_cost(pw, ps, pq, s, m, &sn, &sd) < 0) {
            ctx.error = 1;
            break;
        }
        PyObject *tuple = reduce_pair(sn, sd, gcd_func);
        Py_DECREF(sn);
        Py_DECREF(sd);
        if (tuple == NULL) {
            ctx.error = 1;
            break;
        }
        PyList_SET_ITEM(base, s, tuple);
    }
    if (ctx.error) {
        goto cleanup_tables;
    }

    for (int g = 2; g <= k; g++) {
        PyObject *cur = PyList_New(m + 1);
        if (cur == NULL) {
            ctx.error = 1;
            goto cleanup_tables;
        }
        layers[g] = cur;
        ctx.g = g;
        ctx.max_cut = m - g + 1;
        dc_compute(&ctx, 0, m - g, 1, ctx.max_cut);
        if (ctx.error) {
            goto cleanup_tables;
        }
    }

    /* Left-to-right greedy reconstruction of the lexicographically smallest
     * internal upper bound tuple. */
    Py_ssize_t start = 0;
    int groups_left = k;
    int ncuts = 0;
    while (groups_left > 1) {
        PyObject *table = layers[groups_left];
        PyObject *next_table = layers[groups_left - 1];
        PyObject *state = PyList_GET_ITEM(table, start);  /* borrowed tuple */
        PyObject *sn0 = PyTuple_GET_ITEM(state, 0);       /* borrowed */
        PyObject *sd0 = PyTuple_GET_ITEM(state, 1);       /* borrowed */

        Py_ssize_t chosen = -1;
        Py_ssize_t upper = m - groups_left + 1;
        for (Py_ssize_t cut = start + 1; cut <= upper; cut++) {
            PyObject *sn = NULL, *sd = NULL;
            if (segment_cost(pw, ps, pq, start, cut, &sn, &sd) < 0) {
                ctx.error = 1;
                break;
            }
            PyObject *prev_tuple = PyList_GET_ITEM(next_table, cut);
            PyObject *cn = NULL, *cd = NULL;
            if (candidate_add(prev_tuple, sn, sd, &cn, &cd) < 0) {
                Py_DECREF(sn);
                Py_DECREF(sd);
                ctx.error = 1;
                break;
            }
            Py_DECREF(sn);
            Py_DECREF(sd);
            int eq = rat_eq(cn, cd, sn0, sd0);
            Py_DECREF(cn);
            Py_DECREF(cd);
            if (eq < 0) {
                ctx.error = 1;
                break;
            }
            if (eq == 1) {
                chosen = cut;
                break;
            }
        }
        if (ctx.error || chosen < 0) {
            PyErr_SetString(PyExc_RuntimeError,
                            "failed to reconstruct integer breaks");
            goto cleanup_tables;
        }
        cuts[ncuts++] = chosen;
        start = chosen;
        groups_left--;
    }

    PyObject *breaks = PyList_New(0);
    if (breaks == NULL) {
        goto cleanup_tables;
    }
    if (PyList_Append(breaks, PyList_GET_ITEM(distinct, 0)) < 0) {
        Py_DECREF(breaks);
        goto cleanup_tables;
    }
    for (int c = 0; c < ncuts; c++) {
        if (PyList_Append(breaks, PyList_GET_ITEM(distinct, cuts[c] - 1)) < 0) {
            Py_DECREF(breaks);
            goto cleanup_tables;
        }
    }
    if (PyList_Append(breaks, PyList_GET_ITEM(distinct, m - 1)) < 0) {
        Py_DECREF(breaks);
        goto cleanup_tables;
    }

    Py_DECREF(pw);
    Py_DECREF(ps);
    Py_DECREF(pq);
    for (int g = 1; g <= k; g++) {
        Py_XDECREF(layers[g]);
    }
    free(layers);
    free(cuts);
    Py_DECREF(gcd_func);
    return breaks;

cleanup_tables:
    Py_XDECREF(pw);
    Py_XDECREF(ps);
    Py_XDECREF(pq);
    for (int g = 1; g <= k; g++) {
        Py_XDECREF(layers[g]);
    }
    free(layers);
    free(cuts);
    Py_DECREF(gcd_func);
    if (!PyErr_Occurred()) {
        PyErr_SetString(PyExc_RuntimeError, "integer core computation failed");
    }
    return NULL;
}

static PyObject *
py_integer_breaks(PyObject *self, PyObject *args)
{
    PyObject *distinct = NULL;
    PyObject *weights = NULL;
    int k = 0;
    if (!PyArg_ParseTuple(args, "OOi", &distinct, &weights, &k)) {
        return NULL;
    }
    return integer_breaks_impl(distinct, weights, k);
}

static PyMethodDef integer_core_methods[] = {
    {"integer_breaks", py_integer_breaks, METH_VARARGS,
     "Exact integer Fisher-Jenks breaks core (distinct sorted values, weights, n_classes)."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef integer_core_module = {
    PyModuleDef_HEAD_INIT,
    "_integer_core",
    "Exact arbitrary-precision integer Jenks DP accelerator.",
    -1,
    integer_core_methods,
    NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC
PyInit__integer_core(void)
{
    return PyModule_Create(&integer_core_module);
}
