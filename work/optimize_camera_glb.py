import json
import pathlib
import struct
import subprocess
import tempfile

SOURCE = pathlib.Path('/Users/ravikumar/Downloads/cinema_camera.glb')
OUTPUT = pathlib.Path('frontend/assets/cinema-camera.glb')
MAX_TEXTURE_EDGE = 2048


def pad4(data):
    return data + b'\0' * ((-len(data)) % 4)


raw = SOURCE.read_bytes()
if raw[:4] != b'glTF':
    raise SystemExit('Input is not a GLB file.')
total_size = struct.unpack_from('<I', raw, 8)[0]
json_length, json_type = struct.unpack_from('<II', raw, 12)
if json_type != 0x4E4F534A:
    raise SystemExit('The GLB does not start with a JSON chunk.')
doc = json.loads(raw[20:20 + json_length])
original_doc = json.loads(raw[20:20 + json_length])
bin_header = 20 + json_length
bin_length, bin_type = struct.unpack_from('<II', raw, bin_header)
if bin_type != 0x004E4942:
    raise SystemExit('The GLB has no binary chunk.')
old_bin = raw[bin_header + 8:bin_header + 8 + bin_length]
image_views = {image['bufferView'] for image in doc.get('images', [])}
views = doc.get('bufferViews', [])

# Preserve non-image bytes and remap each existing geometry/accessor view.
ranges = []
for index, view in enumerate(views):
    if index in image_views:
        continue
    start = view.get('byteOffset', 0)
    ranges.append((start, start + view['byteLength'], index))
ranges.sort()
segments = []
for start, end, index in ranges:
    if segments and start <= segments[-1][1]:
        segments[-1][1] = max(segments[-1][1], end)
        segments[-1][2].append(index)
    else:
        segments.append([start, end, [index]])

new_bin = bytearray()
for start, end, indices in segments:
    new_bin = bytearray(pad4(new_bin))
    segment_offset = len(new_bin)
    new_bin.extend(old_bin[start:end])
    for index in indices:
        view = views[index]
        view['byteOffset'] = segment_offset + view.get('byteOffset', 0) - start
        view['buffer'] = 0

with tempfile.TemporaryDirectory(prefix='creator-camera-') as temp_dir:
    temp = pathlib.Path(temp_dir)
    for image_index, image in enumerate(doc.get('images', [])):
        old_view = views[image['bufferView']]
        old_start = old_view.get('byteOffset', 0)
        # The old view's offset was remapped above; use the original view range
        # directly from the untouched GLB JSON copy held in raw_doc.
        original_view = original_doc['bufferViews'][image['bufferView']]
        original_start = original_view.get('byteOffset', 0)
        source_bytes = old_bin[original_start:original_start + original_view['byteLength']]
        suffix = '.jpg' if image['mimeType'] == 'image/jpeg' else '.png'
        source_path = temp / f'image-{image_index}{suffix}'
        output_path = temp / f'image-{image_index}-optimized{suffix}'
        source_path.write_bytes(source_bytes)
        command = ['sips', '-Z', str(MAX_TEXTURE_EDGE)]
        if suffix == '.jpg':
            command.extend(['-s', 'formatOptions', '90'])
        command.extend(['--out', str(output_path), str(source_path)])
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        optimized = output_path.read_bytes()
        new_bin = bytearray(pad4(new_bin))
        image_view = dict(old_view)
        image_view.pop('target', None)
        image_view['buffer'] = 0
        image_view['byteOffset'] = len(new_bin)
        image_view['byteLength'] = len(optimized)
        views[image['bufferView']] = image_view
        new_bin.extend(optimized)
        print(f'image {image_index}: {len(source_bytes):,} -> {len(optimized):,} bytes')

doc['buffers'][0]['byteLength'] = len(new_bin)
json_payload = json.dumps(doc, separators=(',', ':')).encode('utf-8')
json_bytes = json_payload + b' ' * ((-len(json_payload)) % 4)
bin_bytes = pad4(bytes(new_bin))
glb = bytearray(b'glTF' + struct.pack('<II', 2, 0))
glb.extend(struct.pack('<II', len(json_bytes), 0x4E4F534A))
glb.extend(json_bytes)
glb.extend(struct.pack('<II', len(bin_bytes), 0x004E4942))
glb.extend(bin_bytes)
struct.pack_into('<I', glb, 8, len(glb))
OUTPUT.parent.mkdir(parents=True, exist_ok=True)
OUTPUT.write_bytes(glb)
print(f'optimized GLB: {SOURCE.stat().st_size:,} -> {OUTPUT.stat().st_size:,} bytes')
