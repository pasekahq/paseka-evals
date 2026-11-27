import onnx, json, collections, numpy as np, os
from onnx import numpy_helper, TensorProto as TP
E = os.environ.get("ENCODER_WORK_DIR", ".")
m = onnx.load(f"{E}/models-onnx/e5-small/onnx/model_quantized.onnx")
g = m.graph
ops = collections.Counter(n.op_type for n in g.node)
inits = {i.name: i for i in g.initializer}
bytes_by = collections.Counter(); cnt = collections.Counter()
for i in g.initializer:
    sz = len(i.raw_data) or numpy_helper.to_array(i).nbytes
    bytes_by[TP.DataType.Name(i.data_type)] += sz; cnt[TP.DataType.Name(i.data_type)] += 1
big = sorted(((len(i.raw_data) or numpy_helper.to_array(i).nbytes, i.name, TP.DataType.Name(i.data_type), list(i.dims)) for i in g.initializer), reverse=True)[:6]
gathers = [(n.name, [(x, TP.DataType.Name(inits[x].data_type), list(inits[x].dims)) for x in n.input if x in inits]) for n in g.node if n.op_type == "Gather"]
# weight zero points / scale shapes of MatMulInteger
mmi = [n for n in g.node if n.op_type == "MatMulInteger"]
zp_types = collections.Counter(); w_types = collections.Counter(); scale_shapes = collections.Counter()
for n in mmi:
    w = inits.get(n.input[1]); 
    if w is not None: w_types[TP.DataType.Name(w.data_type)] += 1
    if len(n.input) > 3 and n.input[3] in inits:
        z = inits[n.input[3]]; zp_types[(TP.DataType.Name(z.data_type), tuple(z.dims))] += 1
# scale initializers used in Mul after MatMulInteger
sc = collections.Counter()
for n in g.node:
    if n.op_type == "Mul":
        for x in n.input:
            if x in inits and "scale" in x.lower(): sc[tuple(inits[x].dims)] += 1
dql = [n for n in g.node if n.op_type == "DynamicQuantizeLinear"]
res = {"ops": dict(ops), "n_nodes": len(g.node), "bytes_by_dtype": dict(bytes_by), "count_by_dtype": dict(cnt), "biggest": big,
       "gathers": gathers[:5], "n_matmulinteger": len(mmi), "weight_dtypes": dict(w_types),
       "weight_zp": {str(k): v for k, v in zp_types.items()}, "scale_shapes": {str(k): v for k, v in sc.items()},
       "opset": [(o.domain, o.version) for o in m.opset_import], "n_dql": len(dql)}
json.dump(res, open(f"{E}/reports/onnx_inspect.json", "w"), indent=1, default=str)
print(json.dumps(res, indent=1, default=str))
