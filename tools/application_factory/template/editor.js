const form = document.querySelector("#intake-form");
const input = document.querySelector("#image");
const editor = document.querySelector("#editor");
const preview = document.querySelector("#image-preview");
const feedback = document.querySelector("#feedback");
let file;
let bitmap;
let previewURL;
let angle = 0;

input.addEventListener("change", async () => {
  const selected = input.files[0];
  bitmap?.close();
  bitmap = undefined;
  file = selected;
  angle = 0;
  editor.hidden = true;
  URL.revokeObjectURL(previewURL);
  input.setCustomValidity("");
  feedback.textContent = "";
  if (!selected) return;
  try {
    if (selected.size > 2 * 1024 * 1024) throw new Error();
    const decoded = await createImageBitmap(selected);
    if (file !== selected) {
      decoded.close();
      return;
    }
    if (decoded.width * decoded.height > 4_000_000) {
      decoded.close();
      throw new Error();
    }
    bitmap = decoded;
    previewURL = URL.createObjectURL(selected);
    preview.src = previewURL;
    preview.className = "rotation-0";
    editor.hidden = false;
  } catch {
    if (file === selected) input.setCustomValidity("Choose a readable JPEG or PNG within the listed limits.");
  }
});

document.querySelector("#rotate").addEventListener("click", () => {
  angle = (angle + 90) % 360;
  preview.className = `rotation-${angle}`;
  feedback.textContent = `Image rotation is ${angle} degrees.`;
});

form.addEventListener("submit", async (event) => {
  if (angle === 0) return;
  event.preventDefault();
  const submit = form.querySelector('button:not([type])');
  submit.disabled = true;
  try {
    const canvas = document.createElement("canvas");
    const quarterTurn = angle % 180 !== 0;
    canvas.width = quarterTurn ? bitmap.height : bitmap.width;
    canvas.height = quarterTurn ? bitmap.width : bitmap.height;
    const context = canvas.getContext("2d");
    context.translate(canvas.width / 2, canvas.height / 2);
    context.rotate(angle * Math.PI / 180);
    context.drawImage(bitmap, -bitmap.width / 2, -bitmap.height / 2);
    const edited = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
    if (!edited) throw new Error();
    const body = new FormData(form);
    body.set("image", edited, "edited.jpg");
    const response = await fetch(form.action, { method: "POST", body, headers: { Accept: "application/json" } });
    const result = await response.json();
    if (!response.ok) {
      feedback.textContent = result.error;
      return;
    }
    document.querySelector("main").replaceChildren(
      Object.assign(document.createElement("h1"), { textContent: "Submission received" }),
      Object.assign(document.createElement("p"), { textContent: `Case reference ${result.case_id}.` }),
    );
    document.querySelector("h1").setAttribute("tabindex", "-1");
    document.querySelector("h1").focus();
  } catch {
    feedback.textContent = "The submission could not be confirmed. Try again using this form.";
  } finally {
    submit.disabled = false;
  }
});
