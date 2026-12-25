"""KiCad Python child. Read a board without loading any project scripts or plugins."""
import hashlib
import json
from pathlib import Path
import sys
import pcbnew as pcb


def mm(xy):
    return [pcb.ToMM(xy.x), pcb.ToMM(xy.y)]


def rings(poly):
    def coords(line):
        return [mm(line.CPoint(i)) for i in range(line.PointCount())]
    for i in range(poly.OutlineCount()):
        yield dict(shell=coords(poly.COutline(i)),
                   holes=[coords(poly.CHole(i, h)) for h in range(poly.HoleCount(i))])


def read(source, preview=False):
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    board = pcb.LoadBoard(str(source))
    layers = [pcb.F_Cu] + [getattr(pcb, 'In%d_Cu'%i) for i in range(1,board.GetCopperLayerCount()-1)] + [pcb.B_Cu]
    names = {layer:board.GetLayerName(layer) for layer in layers}
    pads, footprints, traces, vias, shapes = [], [], [], [], []
    bbox = board.GetBoardEdgesBoundingBox()
    for part in board.GetFootprints():
        ref = part.GetReference()
        footprints.append(dict(ref=ref, value=part.GetValue(), layer=names.get(part.GetLayer(),''),
            at=mm(part.GetPosition()),angle=part.GetOrientationDegrees(),model_count=len(part.Models())))
        for pad in part.Pads():
            net = pad.GetNetname()
            if not net and not preview:
                continue
            lands = {}
            for layer,name in names.items():
                if pad.IsOnLayer(layer):
                    lands[name]=list(rings(pad.GetEffectivePolygon(layer)))
                    shapes.extend(dict(q,net=net,layer=name) for q in lands[name])
            pads.append(dict(ref=ref+'.'+pad.GetNumber(),net=net,at=mm(pad.GetPosition()),
                             drill_mm=pcb.ToMM(pad.GetDrillSizeX()),size=mm(pad.GetSize()),layers=lands))
            if preview:
                pads[-1]['owner']=ref
    for item in board.GetTracks():
        net = item.GetNetname()
        ident = item.m_Uuid.AsString()
        if isinstance(item,pcb.PCB_VIA):
            position = mm(item.GetPosition())
            active = [names[l] for l in layers if item.IsOnLayer(l)]
            vias.append(dict(net=net,id=ident,at=position,layers=active,drill_mm=pcb.ToMM(item.GetDrillValue())))
            if preview:
                vias[-1]['diameters']={name:pcb.ToMM(item.GetWidth(layer)) for layer,name in names.items() if name in active}
            for layer in active:
                shapes.append(dict(net=net,layer=layer,circle=position,radius=pcb.ToMM(item.GetWidth(board.GetLayerID(layer)))/2))
        elif isinstance(item,pcb.PCB_ARC) and not preview:
            raise ValueError('检测到圆弧铜线，请使用包含圆弧的已核验回路数据。')
        else:
            wire=dict(id=ident,net=net,layer=names[item.GetLayer()],a=mm(item.GetStart()),
                      b=mm(item.GetEnd()),width=pcb.ToMM(item.GetWidth()))
            traces.append(wire)
            if isinstance(item,pcb.PCB_ARC):
                wire['mid']=mm(item.GetMid())
            shapes.append(wire)
    for zone in board.Zones():
        if zone.GetIsRuleArea():
            continue
        for layer,name in names.items():
            if zone.IsOnLayer(layer):
                shapes.extend(dict(q,zone=True,net=zone.GetNetname(),layer=name)
                              for q in rings(zone.GetFilledPolysList(layer)))
    extra={}
    if preview:
        outline=pcb.SHAPE_POLY_SET()
        try:
            valid=board.GetBoardPolygonOutlines(outline,False)
        except TypeError:
            valid=board.GetBoardPolygonOutlines(outline)
        extra['outline']=list(rings(outline)) if valid else []
        shapes=[s for s in shapes if s.get('zone')]
    return dict(board_sha256=digest, layers=list(names.values()), footprints=footprints, ports=pads,
                tracks=traces,vias=vias,shapes=shapes,bounds=[*mm(bbox.GetOrigin()),*mm(bbox.GetEnd())],
                thickness_mm=pcb.ToMM(board.GetDesignSettings().GetBoardThickness()),**extra)


if __name__=='__main__':
    result=read(Path(sys.argv[1]).resolve(), '--preview' in sys.argv[3:])
    Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding='utf-8')
