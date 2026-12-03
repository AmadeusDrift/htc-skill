"""Prepare a two-scene acceptance fixture from the supplied table-runner archive."""
import json
from pathlib import Path
import sys
from zipfile import ZipFile
from io import BytesIO

import numpy as np
from PIL import Image, ImageChops, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from geometry import Mapping, match_edge, polygon_mask
from precision import follow_edge, mapping_distortion, rebalance_levels, refine_alpha


def restore(original, silhouette, protected, fold=False):
    """Make a diagnostic cloth approximation using sampled dark fabric and fixed texture."""
    size = original.size
    width, height = size
    cloth = polygon_mask(size, [silhouette])
    mask = ImageChops.multiply(cloth, ImageChops.invert(protected))
    pixels = np.asarray(original, dtype=float)
    sample_region = pixels[(np.asarray(mask) > 250) & (pixels[..., 0]+8 < pixels[..., 1])
                           & (pixels[..., 1] < 100)]
    tint = np.median(sample_region, axis=0) if len(sample_region) else [38, 62, 57]
    rng = np.random.default_rng(19)
    yy, xx = np.mgrid[:height, :width]
    shade = (1.03 + .04*np.cos(xx/103) + .04*np.sin(yy/118))
    if fold:
        seam = 442 - .088*(xx-358)
        shade *= .80 + .23 / (1 + np.exp(np.clip((yy-seam)/10, -40, 40)))
    grain = rng.normal(0, 2.3, (height, width)) + .94*np.sin(2.9*xx)*np.sin(2.3*yy)
    new_pixels = np.uint8(np.clip(shade[..., None]*tint + grain[..., None], 0, 255))
    return Image.composite(Image.fromarray(new_pixels), original, mask)


def local_foliage(original, zones, dense_core):
    """Find colored needles and berries within visually delimited foreground zones."""
    rgb = np.asarray(original, dtype=np.int16)
    r, g, b = np.moveaxis(rgb, -1, 0)
    green = (g > r - 4) & (r > b + 12) & (g > b * 1.38) & (g > 25)
    red = (r > g * 1.9) & (r > b * 1.45) & (r > 68) & (g < 112)
    color = Image.fromarray(np.uint8((green | red) * 255))
    color = color.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(3))
    sampled = ImageChops.multiply(polygon_mask(original.size, zones), color)
    core = polygon_mask(original.size, dense_core)
    result = ImageChops.lighter(sampled, core).filter(ImageFilter.GaussianBlur(.45))
    # Local trimap around the right branch tips, where yellow ink resembles needles.
    box = (472, 172, 561, 220)
    w, h = box[2]-box[0], box[3]-box[1]
    branch_limits = [[[473,176],[497,176],[514,178],[536,179],[553,189],
                      [550,206],[538,212],[526,214],[514,211],[500,209],
                      [486,207],[474,205]]]
    allowed = polygon_mask(original.size, branch_limits).crop(box)
    patch = rgb[box[1]:box[3], box[0]:box[2]]
    pr, pg, pb = np.moveaxis(patch, -1, 0)
    warm_green = (pg > pb + 10) & (pr < pg * 1.23)
    berries = (pr > 70) & (pr > pg * 1.8) & (pr > pb * 1.55)
    fg = (warm_green | berries) & (np.asarray(allowed) >= 245)
    cloth = (pb >= pg - 6) & (pg > pr - 3)
    trimap = np.full((h, w), 128, dtype=np.uint8)
    trimap[cloth | (np.asarray(allowed) < 16)] = 0
    trimap[fg] = 255
    refined = Image.fromarray(refine_alpha(patch, trimap))
    expanded = Image.new("L", original.size)
    expanded.paste(refined, box[:2])
    return ImageChops.lighter(result, expanded)


def trace_runner_edge(original, guide):
    """Trace the cloth-to-table transition on visible rows, with a narrow search corridor."""
    rgb = np.asarray(original, dtype=np.float32)
    red, green, blue = np.moveaxis(rgb, -1, 0)
    warmth = (red - green) * .65 + (red - blue) * .35
    padded = np.pad(warmth, ((0, 0), (6, 6)), mode="edge")
    offsets = [2, 3, 4, 5, 6]
    width = original.width
    before = sum(padded[:, 6-offset:6-offset+width] for offset in offsets) / len(offsets)
    after = sum(padded[:, 6+offset:6+offset+width] for offset in offsets) / len(offsets)
    local = (padded[:, 7:7+width] - padded[:, 5:5+width]) / 20
    score = (after-before) / 12 + local
    anchors = [(y, x) for x, y in guide[:9]]
    first_y = anchors[0][0]
    path = follow_edge(score, anchors, radius=14)
    return [[path[y-first_y], y] for y in range(first_y, anchors[-1][0]+1, 2)]


def main():
    archive, folder = Path(sys.argv[1]), Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=False)
    top = [[321, 119], [673, 118], [682, 967], [316, 969]]
    far_left, far_right = [64, 121], [401, 117]
    lower_left, lower_right = [373, 888], [846, 830]
    a, b, c = ([349,427],[821,383]), ([359,443],[842,398]), ([367,464],[848,420])
    upper_right = [[547,220],[588,240],[627,261],[660,280],[688,300],[724,320],
                   [757,340],[790,361],[811,375],a[1]]
    rim = [[826,385],[834,391],b[1],[846,407],c[1]]
    side = [[848,465],[847,510],[847,560],[846,605],[846,652],[846,706],
            [847,770],[846,816],lower_right]
    bottom = [[839,833],[804,839],[720,851],[615,864],[516,875],[416,886],lower_left]
    shape = [far_left,far_right,*upper_right,*rim,*side,*bottom,[371,660],[371,525],c[0],b[0],a[0]]
    objects = {
        "glass": ("translucent", [[24,87],[28,81],[46,76],[85,74],[105,78],[114,86],
            [114,118],[112,137],[109,156],[103,170],[95,183],[85,189],[70,189],
            [53,185],[42,176],[33,158],[28,138],[25,114]]),
        "candle": ("opaque", [[377,89],[382,83],[395,79],[421,77],[447,78],[466,82],
            [475,89],[477,109],[476,163],[473,192],[468,205],[460,211],
            [444,215],[416,218],[389,219],[373,216],[368,200],[369,125]]),
        "cone": ("opaque", [[304,188],[305,172],[309,160],[321,149],[328,143],
            [339,139],[347,138],[350,141],[359,143],[366,150],[374,151],
            [376,159],[377,174],[369,183],[366,198],[355,207],[344,211],
            [326,211],[312,205],[306,200]]),
        "ornament": ("opaque", [[359,193],[365,183],[377,177],[388,176],[400,179],
            [408,186],[412,196],[411,205],[406,216],[396,222],[383,224],
            [373,221],[364,214],[359,205]]),
    }
    foliage = [
        [[221,135],[233,94],[260,58],[302,38],[351,53],[366,88],[368,135],
         [338,152],[319,177],[302,196],[286,189],[264,172],[232,167]],
        [[470,114],[498,107],[526,115],[545,129],[562,145],[579,154],
         [607,177],[606,196],[587,202],[581,217],[559,218],[541,211],[519,207],
         [508,207],[495,199],[474,192]]]
    dense_foliage = [
        [[222,122],[230,112],[250,110],[276,112],[298,117],[325,126],
         [348,132],[348,144],[326,147],[312,155],[306,164],[289,161],
         [276,157],[263,154],[255,150],[241,146],[228,142],[223,136]],
        [[474,149],[488,139],[506,144],[519,156],[536,166],[558,175],
         [581,186],[572,194],[553,191],[535,187],[521,184],[503,179],
         [489,177],[476,168]],
    ]
    def instance(outline, protection, faces, folds=None):
        return {"id":"runner", "basis":"estimated", "product":[outline], "printable":[outline],
                "protected":protection, "faces":faces, "folds":folds or []}
    def face(start, end, target, outline, part):
        return {"source":[[.02,start],[.98,start],[.98,end],[.02,end]],
                "target":target,"mask":[outline],"part":part}
    curve = [(1-t)*(1-2*t)*np.asarray(a) + 4*t*(1-t)*np.asarray(b) + t*(2*t-1)*np.asarray(c)
             for t in np.linspace(0.,1.,6)]
    guides = [np.array([far_left,far_right]),*curve,np.array([lower_left,lower_right])]
    levels = np.r_[.04,np.linspace(.620,.688,6),.974]
    targets = [np.vstack([u,v[::-1]]).tolist() for u,v in zip(guides,guides[1:])]
    temporary = [Mapping(face(lo,hi,q,q,"rounded-edge")["source"],q)
                 for lo,hi,q in zip(levels,levels[1:],targets)]
    for i in range(len(temporary)-1,0,-1):
        previous = temporary[i-1]
        edge = [[.02,levels[i]],[.98,levels[i]]]
        adjusted = previous.target.copy()
        adjusted[[3,2]] = temporary[i].project(edge)
        temporary[i-1] = match_edge(temporary[i],Mapping(previous.source,adjusted),edge)
    factors = [mapping_distortion(temporary[i-1],temporary[i],[[.02,v],[.98,v]])["scale_balance"]
               for i,v in enumerate(levels[1:-1],1)]
    fitted_guides = [guides[0], *(temporary[i].project([[.02,v],[.98,v]])
                                  for i,v in enumerate(levels[1:-1],1)), guides[-1]]
    levels = rebalance_levels(levels,factors)
    def stretch(line):
        left, right = line
        extension = (right-left) * .10
        return [(left-extension).tolist(),(right+extension).tolist()]
    expanded = [stretch(line) for line in fitted_guides]
    faces = [face(lo,hi,q,[*expanded[i],*expanded[i+1][::-1]],
                  "top" if i==0 else "front" if i==len(targets)-1 else "rounded-edge")
             for i,(lo,hi,q) in enumerate(zip(levels,levels[1:],targets))]
    faces[-1]["mask"] = [[*expanded[-2],*side,*bottom,[371,660],[371,525]]]
    folds = [{"faces":[i,i-1],"edge":[[.02,levels[i]],[.98,levels[i]]],
              "max_corner_drift":12,"snap_endpoints":True} for i in range(len(targets)-1,0,-1)]
    scenes = [
        ("03", "03 Overhead", top, instance(top, [], [{"source":[[.008,.004],[.992,.004],[.992,.996],[.008,.996]],"target":top}])),
        ("01", "01 Rounded transition and occlusion", shape, instance(shape, [], faces, folds)),
    ]
    manifest = {"id":"table-runner", "document":[1000,1000], "canvas":[330,900], "ppi":72, "scenes":[]}
    with ZipFile(archive) as package:
        for key, label, outline, item in scenes:
            name = next(n for n in package.namelist() if n.rsplit("/",1)[-1].startswith(key+"-"))
            original = Image.open(BytesIO(package.read(name))).convert("RGB")
            original.save(folder / f"{key}.png")
            protection = Image.new("L", original.size)
            if key == "01":
                border = trace_runner_edge(original, upper_right)
                outline = [far_left, far_right, *border, a[1], *rim, *side, *bottom,
                           [371,660],[371,525],c[0],b[0],a[0]]
                item["product"] = item["printable"] = [outline]
                masks = [(name,kind,polygon_mask(original.size,[path])) for name,(kind,path) in objects.items()]
                masks.append(("foliage","opaque",local_foliage(original,foliage,dense_foliage)))
                item["occluders"] = []
                for obj_id, kind, mask in masks:
                    path = f"01-{obj_id}.png"
                    mask.save(folder / path)
                    protection = ImageChops.lighter(protection, mask)
                    item["occluders"].append({"id":obj_id,"kind":kind,"mask":path,"basis":"estimated"})
            restore(original, outline, protection, key=="01").save(folder / f"{key}-base.png")
            manifest["scenes"].append({"label":label, "original":f"{key}.png", "base":f"{key}-base.png",
                                       "base_status":"estimated", "instances":[item]})
    (folder / "project.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()



